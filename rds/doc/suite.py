"""Unified whole-repo 6-dimension paper metric suite & rewrite anti-regression lock (`rds.doc.suite`).

Zero LLM tokens unless `--with-review` / `--prepare-review` is explicitly requested.
Unifies `formal_integrity`, `prose_ai_flavor`, `table_exhibit_parity`, `layout_geometry`,
`figure_craft`, and optional `simulated_review` without cross-dimension double counting.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.doc.audit_behavior as audit_behavior
import rds.doc.audit_claims as audit_claims
import rds.doc.audit_prose as audit_prose
import rds.doc.fig_audit as fig_audit
import rds.doc.gate as doc_gate
import rds.doc.layout as doc_layout
import rds.doc.pdf_visual as pdf_visual
import rds.doc.review_core as review_core
import rds.doc.review_panel as review_panel
import rds.doc.tex_parse as tex_parse

DIMENSIONS: tuple[str, ...] = ("formal_integrity", "prose_ai_flavor", "table_exhibit_parity", "layout_geometry", "figure_craft", "simulated_review")
CANONICAL_OWNER: dict[str, str] = {
    "SHRINK_RESIZEBOX": "layout_geometry", "SHRINK_SCALEBOX": "layout_geometry", "TAB-RESIZEBOX-CRAM": "layout_geometry",
    "CLARITY-LONG-SENTENCE": "prose_ai_flavor", "RHYTHM-LONG-RUN": "prose_ai_flavor", "UNDEFINED_REF": "formal_integrity",
    "TAB-SLASH-CRAM": "table_exhibit_parity", "TAB-HEADER-UNDEFINED": "table_exhibit_parity", "TAB-SPARSE-VOID": "table_exhibit_parity",
    "TAB-CAPTION-BOILERPLATE": "table_exhibit_parity", "PARITY-CAPTION-COL": "table_exhibit_parity", "PARITY-PROSE-TABLE": "table_exhibit_parity",
}
_TABLE_PARITY_PREFIXES = ("TAB-", "PARITY-", "SPINE-FLOAT-", "CAPTION-")
_TABLE_PARITY_EXACT = frozenset({"LEAK-RUNAWAY-CAPTION", "CONCEPT-FIG-TEXT-DRIFT"})
_TEX_INPUT_RE = re.compile(r"\\(?:input|include)(?![A-Za-z@])\s*\{([^}]+)\}|\\input(?![A-Za-z@])[ \t]+([^\s%\\{}]+)")
_VERBATIM_ENV_RE = re.compile(r"\\begin\{(verbatim|lstlisting|minted)\*?\}.*?\\end\{\1\*?\}|\\verb\*?(?P<vd>[^\sA-Za-z\r\n])[^\r\n]*?(?P=vd)", re.S)
_COMMENT_ENV_RE = re.compile(r"\\begin\{comment\}.*?\\end\{comment\}", re.S)
_INCLUDEGRAPHICS_RE = re.compile(r"\\includegraphics\*?(?:\s*\[[^\]]*\])?\s*\{([^}]+)\}")
_GRAPHICSPATH_RE = re.compile(r"\\graphicspath\s*\{((?:\{[^{}]*\}\s*)+)\}")
_LABEL_RE = re.compile(r"\\label\s*\{([^}]+)\}")
_REF_RE = re.compile(r"\\(?:ref|eqref|autoref|cref|Cref|pageref|subref)\*?\s*\{([^}]+)\}")
_SEC_SPLIT_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}|\\begin\{(abstract)\}|\\(appendix)\b|\\begin\{(appendices)\}")
_TABLE_BLOCK_RE = re.compile(r"\\begin\{(table\*?|sidewaystable\*?|longtable)\}[\s\S]*?\\end\{\1\}")
_DIM_UNIT_RE = re.compile(r"(?<![A-Za-z0-9_.])[-+]?\d+(?:\.\d+)?(?:\s*(?:pt|bp|pc|em|ex|cm|mm|\\linewidth|\\textwidth|\\columnwidth)|in)\b", re.I)
_SIG_LINE_RE = re.compile(r"(?<=[\w./-]):L?\d+(?:-\d+)?\b|\bL\d+(?:-\d+)?(?=\s*:|\s|$)")
_VENUE_PREAMBLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("acl", re.compile(r"\\usepackage(?:\[[^\]]*\])?\{(?:acl|emnlp|naacl|eacl|arr)\b|acl_natbib", re.I)),
    *((v, re.compile(rf"\\usepackage(?:\[[^\]]*\])?\{{{v}", re.I)) for v in ("icml", "neurips", "iclr", "cvpr")),
)
_FIG_ASSET_EXTS = (".pdf", ".png", ".jpg", ".jpeg", ".eps")
_FIG_EXPLICIT_EXTS = (*_FIG_ASSET_EXTS, ".svg")


def _same_path(a: Path, b: Path) -> bool:
    try: return a.expanduser().resolve() == b.expanduser().resolve() or (a.exists() and b.exists() and os.path.samefile(a, b))
    except OSError: return False


def _pick_root_tex(directory: Path, cfg: dict[str, Any] | None = None) -> Path | None:
    return tex_parse.resolve_main_tex(directory, cfg=cfg, include_latex_subdir=False, require_doc_root=True)


def resolve_paper_root(target: Path, *, single_file: bool = False) -> tuple[Path, Path | None]:
    """Auto-resolve a section file or subdir upward to the enclosing paper root (and main `.tex`)."""
    p = target.expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"target path does not exist: {target}")
    if single_file:
        return (p.parent, p) if p.is_file() else (p, _pick_root_tex(p))
    if p.is_file() and p.suffix.lower() == ".tex":
        try:
            if tex_parse._is_doc_root(p.read_text(encoding="utf-8-sig", errors="replace")):
                return p.parent, p
        except OSError:
            pass
    start = p.parent if p.is_file() else p
    anc = [start, *start.parents[:3]]
    for d in anc:
        if (d / "paper_gate.json").is_file():
            return d, _pick_root_tex(d, doc_gate.load_config(d))
    for d in anc:
        if root_tex := _pick_root_tex(d):
            return d, root_tex
    if p.is_dir():
        for sub in ("paper", "latex", "manuscript"):
            if (sd := p / sub).is_dir() and ((sd / "paper_gate.json").is_file() or _pick_root_tex(sd)):
                return sd.resolve(), _pick_root_tex(sd, doc_gate.load_config(sd) if (sd / "paper_gate.json").is_file() else None)
    return (p.parent, p if p.suffix.lower() == ".tex" else None) if p.is_file() else (p, None)


def _resolve_tex_input(ref: str, root_res: Path, cur_dir: Path, main_dir: Path | None = None) -> Path | None:
    if not (r := ref.strip()):
        return None
    for base in dict.fromkeys([*([main_dir] if main_dir is not None else []), cur_dir, root_res]):
        for cand in (base / r, base / f"{r}.tex"):
            try: cr = cand.resolve(strict=True)
            except OSError: continue
            if cr.is_file() and cr.suffix.lower() == ".tex" and cr.is_relative_to(root_res) and not (tex_parse.EXCLUDED_TEX_DIRS & set(cr.relative_to(root_res).parts[:-1])):
                return cr
    return None


def discover_active_tex_files(
    paper_root: Path, *, main_tex: Path | None = None, cfg: dict[str, Any] | None = None,
    single_file_path: Path | None = None, missing_out: list[tuple[str, str]] | None = None,
) -> list[tuple[str, Path, str]]:
    """Collect active `.tex` files in document order (walking `\\input`/`\\include`)."""
    root_res = paper_root.resolve()
    if single_file_path is not None and single_file_path.is_file():
        rp = single_file_path.resolve()
        return [(rp.relative_to(root_res).as_posix() if rp.is_relative_to(root_res) else rp.name, rp, rp.read_text(encoding="utf-8-sig", errors="replace"))]
    ordered, seen, seen_miss = [], set(), set()
    main_dir = main_tex.resolve().parent if (main_tex is not None and main_tex.is_file()) else root_res

    def _visit(fp: Path) -> None:
        try: rp = fp.resolve(strict=True)
        except OSError: return
        if rp in seen or not rp.is_file() or rp.suffix.lower() != ".tex" or not rp.is_relative_to(root_res):
            return
        if tex_parse.EXCLUDED_TEX_DIRS & set(rp.relative_to(root_res).parts[:-1]):
            return
        seen.add(rp)
        rel_s, raw = rp.relative_to(root_res).as_posix(), rp.read_text(encoding="utf-8-sig", errors="replace")
        ordered.append((rel_s, rp, raw))
        scan = tex_parse.mask_macro_defs(_COMMENT_ENV_RE.sub("", tex_parse.strip_tex_comments(_VERBATIM_ENV_RE.sub("", raw))))
        for m in _TEX_INPUT_RE.finditer(scan):
            if not (ref := (m.group(1) if m.group(1) is not None else (m.group(2) or "")).strip()):
                continue
            if child := _resolve_tex_input(ref, root_res, rp.parent, main_dir):
                _visit(child)
            elif missing_out is not None and "\\" not in ref and "#" not in ref and (rel_s, ref) not in seen_miss:
                if Path(ref).suffix.lower() not in ("", ".tex") and any((b / ref).is_file() and (b / ref).resolve().is_relative_to(root_res) for b in dict.fromkeys((main_dir, rp.parent, root_res))):
                    continue
                seen_miss.add((rel_s, ref))
                missing_out.append((rel_s, ref))

    if main_tex is not None and main_tex.is_file():
        _visit(main_tex)
    if ordered:
        return ordered
    patterns = (cfg or {}).get("sources") or ["*.tex", "sections*/*.tex", "appendices*/*.tex"]
    mt_rel = main_tex.resolve().relative_to(root_res).as_posix() if (main_tex and main_tex.resolve().is_relative_to(root_res)) else str((cfg or {}).get("main_tex") or (cfg or {}).get("main") or "").strip()
    return [(rel.as_posix(), p, txt) for rel, p, txt in tex_parse.select_active_tex_files(root_res, patterns=patterns, main_tex=mt_rel)]


def _expand_active_tex(paper_root: Path, main_tex: Path | None, active_files: list[tuple[str, Path, str]], *, single_file: bool = False) -> tuple[str, list[str]]:
    root_res = paper_root.resolve()
    main_dir = main_tex.resolve().parent if (main_tex is not None and main_tex.is_file()) else root_res
    def _segs(fp: Path, stack: set[Path]) -> list[tuple[str, str]]:
        try: rp = fp.resolve(strict=True)
        except OSError: return []
        if rp in stack or len(stack) > 32 or not rp.is_file() or rp.suffix.lower() != ".tex" or not rp.is_relative_to(root_res):
            return []
        if tex_parse.EXCLUDED_TEX_DIRS & set(rp.relative_to(root_res).parts[:-1]):
            return []
        stack.add(rp)
        try:
            rel_s, raw, verbs, macs = rp.relative_to(root_res).as_posix(), rp.read_text(encoding="utf-8-sig", errors="replace"), [], []
            v_masked = _VERBATIM_ENV_RE.sub(lambda m: (verbs.append(m.group(0)) or f"\x00VERB{len(verbs) - 1}\x00"), raw)
            masked = tex_parse.mask_macro_defs(_COMMENT_ENV_RE.sub(lambda m: "\n" * m.group(0).count("\n"), tex_parse.strip_tex_comments(v_masked)), stash=macs, tag="\x00MAC")
            def _un(s: str) -> str:
                if macs: s = re.sub(r"\x00MAC(\d+)\x00", lambda mm: macs[int(mm.group(1))], s)
                return re.sub(r"\x00VERB(\d+)\x00", lambda mv: verbs[int(mv.group(1))], s) if verbs else s
            segs, pos = [], 0
            for m in _TEX_INPUT_RE.finditer(masked):
                segs.append((_un(masked[pos : m.start()]), rel_s))
                ref = (m.group(1) if m.group(1) is not None else (m.group(2) or "")).strip()
                if child := _resolve_tex_input(ref, root_res, rp.parent, main_dir):
                    segs.extend([("\n", rel_s), *_segs(child, stack), ("\n", rel_s)])
                else:
                    segs.append((_un(m.group(0)), rel_s))
                pos = m.end()
            segs.append((_un(masked[pos:]), rel_s))
            return segs
        finally:
            stack.discard(rp)
    segs = _segs(main_tex, set()) if (main_tex is not None and main_tex.is_file() and not single_file) else [(tex_parse.strip_tex_comments(txt) + "\n\n", rel) for rel, _, txt in active_files]
    owners: list[str] = [""]
    for txt_s, owner in segs:
        parts = txt_s.split("\n")
        if parts[0].strip() and not owners[-1]:
            owners[-1] = owner
        owners.extend(owner if ln_txt.strip() else "" for ln_txt in parts[1:])
    return "".join(t for t, _ in segs), owners


def infer_venue(paper_root: Path, main_tex: Path | None, cfg: dict[str, Any], active_files: list[tuple[str, Path, str]], explicit: str = "auto") -> str:
    if (v := (explicit or "auto").strip().lower()) and v != "auto": return v
    if cfg_v := str(cfg.get("venue") or "").strip().lower(): return cfg_v
    head = "\n".join(txt[:3000] for _, _, txt in active_files[:2])
    for name, rx in _VENUE_PREAMBLE_PATTERNS:
        if rx.search(head): return name
    stem = (main_tex.stem if main_tex else paper_root.name).lower()
    return next((n for n in ("acl", "icml", "neurips", "iclr", "cvpr") if n in stem), "arxiv")


def _extract_code(msg: str, default: str = "CHECK") -> str:
    s = re.sub(r"^(?:gate|formal|narrative|layout):\s*", "", msg.strip())
    if m := re.match(r"^([A-Z][A-Z0-9_-]{2,})\b", s): return m.group(1)
    if m := re.match(r"^([a-z][a-z0-9_-]{2,})(?:[\s:]|$)", s):
        tok = m.group(1).upper().replace("_", "-")
        return "PROCESS-LEAK" if tok == "PROCESS" else tok
    return default


def _expand_sigs(sev: str, code: str, msg: str) -> list[str]:
    if code == "NARR-BLOG-REGISTER" and (m := re.search(r"phrasing \(([^)]+)\)", msg)):
        if items := [x.strip().lower() for x in m.group(1).split(",") if x.strip()]: return [f"{sev}:{code}|{it}" for it in items]
    if code == "NARR-AI-SLOP-VOCAB" and (m := re.search(r"^([^:]+):.*?\(\d+\):\s*([^;]+)", msg)):
        if items := [x.strip().lower() for x in m.group(2).split(",") if x.strip()]: return [f"{sev}:{code}|{m.group(1).strip()}|{it}" for it in items]
    norm = re.sub(r"\s+", " ", _SIG_LINE_RE.sub("", msg or "")).strip()[:120]
    return [f"{sev}:{code}|{norm}"]


def _bucket_dim(err_items: list[tuple[str, str]], warn_items: list[tuple[str, str]], *, status_override: str | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    err_c, warn_c = dict(sorted(Counter(c for c, _ in err_items).items())), dict(sorted(Counter(c for c, _ in warn_items).items()))
    counts = dict(sorted((Counter(err_c) + Counter(warn_c)).items()))
    err_sigs = dict(sorted(Counter(s for c, m in err_items for s in _expand_sigs("E", c, m)).items()))
    warn_sigs = dict(sorted(Counter(s for c, m in warn_items for s in _expand_sigs("W", c, m)).items()))
    out: dict[str, Any] = {
        "status": status_override or ("FAIL" if err_items else ("WARN" if warn_items else "PASS")),
        "errors": len(err_items), "warnings": len(warn_items), "codes": sorted(counts), "code_counts": counts,
        "error_counts": err_c, "warning_counts": warn_c, "error_signatures": err_sigs, "warning_signatures": warn_sigs,
        "code_fingerprints": sorted([*(f"E:{c}#{n}" for c, n in err_c.items()), *(f"W:{c}#{n}" for c, n in warn_c.items())]),
        "error_samples": [f"[{c}] {m[:160]}" for c, m in err_items[:12]], "warning_samples": [f"[{c}] {m[:160]}" for c, m in warn_items[:12]],
    }
    if extra: out.update(extra)
    return out


def _run_figure_craft(paper_root: Path, active_files: list[tuple[str, Path, str]]) -> dict[str, Any]:
    search_dirs = [paper_root]
    for _, fp, raw in active_files:
        for gm in _GRAPHICSPATH_RE.finditer(tex_parse.strip_tex_comments(raw)):
            for sub in re.findall(r"\{([^{}]+)\}", gm.group(1)):
                for base_g in (paper_root, fp.parent):
                    if (cand := (base_g / sub.strip()).resolve()).is_dir() and cand not in search_dirs:
                        search_dirs.append(cand)
        if fp.parent not in search_dirs:
            search_dirs.append(fp.parent)
    figs, missing, seen, seen_miss = [], [], set(), set()
    for rel, fp, raw in active_files:
        clean = tex_parse.mask_macro_defs(_COMMENT_ENV_RE.sub("", tex_parse.strip_tex_comments(_VERBATIM_ENV_RE.sub("", raw))))
        for m in _INCLUDEGRAPHICS_RE.finditer(clean):
            ref = m.group(1).strip()
            if not ref or "\\" in ref or "#" in ref: continue
            exts = ("",) if Path(ref).suffix.lower() in _FIG_EXPLICIT_EXTS else ("", *_FIG_ASSET_EXTS)
            found = next((cand.resolve() for base in dict.fromkeys((paper_root, fp.parent, *search_dirs)) for ext in exts for cand in [base / f"{ref}{ext}"] if cand.is_file() and cand.suffix.lower() in _FIG_EXPLICIT_EXTS), None)
            if found is None:
                if (rel, ref) not in seen_miss: seen_miss.add((rel, ref)); missing.append((rel, ref))
            elif found not in seen: seen.add(found); figs.append(found)

    errs: list[tuple[str, str]] = [("MISSING_FIGURE_ASSET", f"{rel}: unresolved \\includegraphics{{{ref}}}") for rel, ref in missing]
    warns, audited, fig_paths = [], [], [str(p) for p in figs]
    for fig_p in figs:
        if fig_p.suffix.lower() not in (".pdf", ".png"): continue
        if fig_p.suffix.lower() == ".pdf" and fig_p.with_suffix(".png").is_file() and (png_s := str(fig_p.with_suffix(".png").resolve())) not in fig_paths:
            fig_paths.append(png_s)
        rel = fig_p.relative_to(paper_root).as_posix() if fig_p.is_relative_to(paper_root) else fig_p.name
        audited.append(rel)
        res: dict[str, Any] | None = None
        try:
            if fig_p.suffix.lower() == ".png": res = fig_audit.audit_figure(fig_p, tex_root=paper_root)
            elif fig_p.with_suffix(".png").is_file(): res = fig_audit.audit_figure(fig_p.with_suffix(".png"), tex_root=paper_root)
            else:
                src_p, mf_p, fitz_mod = fig_audit._discover_source(fig_p), fig_audit._discover_manifest(fig_p), fig_audit._ensure_fitz()
                if fitz_mod is not None:
                    with tempfile.TemporaryDirectory(prefix="rds_fig_ro_") as td:
                        tmp_pdf, tmp_png = Path(td) / fig_p.name, Path(td) / f"{fig_p.stem}.png"
                        shutil.copy2(fig_p, tmp_pdf)
                        try:
                            with fitz_mod.open(tmp_pdf) as doc:
                                if len(doc): doc[0].get_pixmap(dpi=150, alpha=False).save(tmp_png)
                        except Exception: pass
                        if tmp_png.is_file(): res = fig_audit.audit_figure(tmp_png, source_path=src_p, manifest_path=mf_p, tex_root=paper_root)
                if res is None:
                    p_res = pdf_visual.check_figure_parity(fig_p, tex_root=paper_root, fig_stem=fig_p.stem)
                    res = {"blocking_issues": list(p_res.get("errors") or []), "warnings": list(p_res.get("warnings") or [])}
        except Exception as exc:
            warns.append(("FIGURE_FALLBACK", f"{rel}: {exc}"))
            pdf_cand = fig_p if fig_p.suffix.lower() == ".pdf" else (fig_p.with_suffix(".pdf") if fig_p.with_suffix(".pdf").is_file() else None)
            fb_errs: list[str] = []
            fb_warns: list[str] = []
            if pdf_cand is not None:
                try:
                    insp = fig_audit._inspect_pdf_bytes(pdf_cand, allow_raster=True) if hasattr(fig_audit, "_inspect_pdf_bytes") else []
                    if isinstance(insp, list):
                        fb_errs.extend(str(e) for e in insp)
                    elif isinstance(insp, dict):
                        fb_errs.extend(str(e) for e in (insp.get("errors") or insp.get("blocking_issues") or []))
                        fb_warns.extend(str(w) for w in (insp.get("warnings") or []))
                except Exception:
                    pass
                try:
                    p_res = pdf_visual.check_figure_parity(pdf_cand, tex_root=paper_root, fig_stem=fig_p.stem)
                    fb_errs.extend(str(e) for e in (p_res.get("errors") or []))
                    fb_warns.extend(str(w) for w in (p_res.get("warnings") or []))
                except Exception:
                    pass
            res = {"blocking_issues": fb_errs, "warnings": fb_warns}
        for msg in res.get("blocking_issues") or []: errs.append((msg.split(":", 1)[0].strip().upper().replace(" ", "_") or "FIGURE_DEFECT", f"{rel}: {msg}"))
        for msg in res.get("warnings") or []: warns.append((msg.split(":", 1)[0].strip().upper().replace(" ", "_") or "FIGURE_WARN", f"{rel}: {msg}"))
    return _bucket_dim(errs, warns, extra={"figures_audited": audited, "figure_paths": fig_paths, "missing_figures": [ref for _, ref in missing]})


def _norm_num_key(dec: Any, pct: bool) -> str:
    s = format(dec, "f")
    if "." in s: s = s.rstrip("0").rstrip(".")
    return ("0" if s in ("-0", "") else s) + ("%" if pct else "")


def _extract_num_values(clean_tex: str) -> Counter[str]:
    s = re.sub(r"\\(?:label|ref|eqref|autoref|cref|Cref|pageref|subref|cite[a-zA-Z]*|includegraphics|input|include|url|href)\*?(?:\s*\[[^\]]*\])*\s*\{[^{}]*\}", " ", clean_tex)
    return Counter(_norm_num_key(d, p) for d, p in tex_parse.extract_numeric_tokens(_DIM_UNIT_RE.sub(" ", s)))


def extract_factual_anchors(active_files: list[tuple[str, Path, str]], *, expanded_text: str | None = None) -> dict[str, Any]:
    combined = tex_parse.mask_macro_defs(tex_parse.strip_tex_comments(expanded_text)) if expanded_text is not None else "\n\n".join(tex_parse.mask_macro_defs(tex_parse.strip_tex_comments(raw)) for _, _, raw in active_files)
    doc_body = combined.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0] if "\\begin{document}" in combined else combined
    labels = {m.group(1).strip() for m in _LABEL_RE.finditer(doc_body) if m.group(1).strip()}
    cite_c = Counter(tex_parse.cite_keys(doc_body))
    refs = {k.strip() for m in _REF_RE.finditer(doc_body) for k in m.group(1).split(",") if k.strip()}
    marks, sec_counts, sec_vals, abs_vals = list(_SEC_SPLIT_RE.finditer(doc_body)), {}, {}, Counter()
    if marks:
        in_app = False
        for i, m in enumerate(marks):
            seg = doc_body[m.start() : (marks[i + 1].start() if i + 1 < len(marks) else len(doc_body))]
            if m.group(3) or m.group(4): in_app, key = True, "appendix_lead"
            elif m.group(2): key, seg = "abstract", seg.split("\\end{abstract}", 1)[0]; abs_vals.update(_extract_num_values(seg))
            else: key = (f"app:{t}" if in_app else t) if (t := " ".join(tex_parse.latex_to_text(m.group(1)).split())[:48] or f"sec_{i + 1}") else f"sec_{i + 1}"
            vals = _extract_num_values(seg)
            sec_counts[key] = sec_counts.get(key, 0) + sum(vals.values())
            sec_vals.setdefault(key, Counter()).update(vals)
    else:
        vals = _extract_num_values(doc_body); sec_counts["body"], sec_vals["body"] = sum(vals.values()), vals
    app_split = re.split(r"\\appendix\b|\\begin\{appendices\}", doc_body, maxsplit=1)
    main_tabs = "\n".join(m.group(0) for m in _TABLE_BLOCK_RE.finditer(app_split[0]))
    all_tabs = "\n".join(m.group(0) for m in _TABLE_BLOCK_RE.finditer(doc_body))
    all_vals, tab_vals = _extract_num_values(doc_body), _extract_num_values(all_tabs)
    tab_app_vals = _extract_num_values(main_tabs) + _extract_num_values(app_split[1] if len(app_split) > 1 else "")
    return {
        "labels": sorted(labels), "cites": sorted(cite_c), "cite_counts": dict(sorted(cite_c.items())), "refs": sorted(refs),
        "section_numeric_anchors": sec_counts, "section_numeric_values": {k: dict(sorted(v.items())) for k, v in sec_vals.items()},
        "total_numeric_anchors": sum(sec_counts.values()), "table_and_appendix_numeric_anchors": sum(tab_app_vals.values()),
        "table_and_appendix_numeric_values": dict(sorted(tab_app_vals.items())), "numeric_values": dict(sorted(all_vals.items())),
        "table_numeric_values": dict(sorted(tab_vals.items())), "abstract_numeric_values": dict(sorted(abs_vals.items())),
    }


def _compute_overall_status(dims: dict[str, dict[str, Any]]) -> str:
    active = [d for d in dims.values() if d.get("status") not in ("SKIPPED", "PREPARED")]
    return "FAIL" if any(int(d.get("errors") or 0) > 0 for d in active) else ("WARN" if any(int(d.get("warnings") or 0) > 0 for d in active) else "PASS")


def run_paper_suite(
    target: Path, *, venue: str = "auto", single_file: bool = False,
    with_review: bool = False, prepare_review: bool = False, review_runner: Any = None,
) -> dict[str, Any]:
    """Run all deterministic whole-repo checks (+ optional simulated close-read) without double counting."""
    if with_review and prepare_review:
        raise ValueError("--with-review and --prepare-review are mutually exclusive")
    t_res = target.expanduser().resolve()
    paper_root, main_tex = resolve_paper_root(t_res, single_file=single_file)
    cfg, missing_tex = doc_gate.load_config(paper_root), []
    active_files = discover_active_tex_files(paper_root, main_tex=main_tex, cfg=cfg, single_file_path=(t_res if (single_file and t_res.is_file()) else None), missing_out=missing_tex)
    eff_venue = infer_venue(paper_root, main_tex, cfg, active_files, explicit=venue)
    expanded_text, line_owners = _expand_active_tex(paper_root, main_tex, active_files, single_file=single_file)
    deduped: list[dict[str, Any]] = []
    pg_srcs, rep_pg = [doc_gate.Src(rel, p, txt, txt) for rel, p, txt in active_files], doc_gate.Report()
    if not pg_srcs: rep_pg.errors.append(f"no LaTeX source files matched under {paper_root}")
    consumed = set() if (single_file and t_res.is_file()) else doc_gate.check_single_tex_source(paper_root, pg_srcs, cfg, rep_pg, allow_sorry=True)
    doc_gate.check_refs_and_cites(paper_root, pg_srcs, rep_pg); doc_gate.check_tex_syntax_and_host_leaks(pg_srcs, rep_pg)
    doc_gate.check_prose_and_leaks(pg_srcs, cfg, rep_pg, allow_sorry=True, consumed_sorries=consumed)
    pg_errs, pg_warns = [f"gate: {e}" for e in rep_pg.errors], [f"gate: {w}" for w in rep_pg.warnings]
    if not (single_file and t_res.is_file()):
        b_path, b_err = audit_claims.discover_bindings_path(paper_root, cfg=cfg)
        if b_err: pg_errs.append(f"formal: {b_err}")
        f_errs, f_stats = audit_claims.verify_manuscript(paper_root, b_path, allow_placeholders=True, no_sorry=False, sources=[(Path(rel), p, txt) for rel, p, txt in active_files])
        pg_errs.extend(f"formal: {e}" for e in f_errs); pg_warns.extend(f"formal: {w}" for w in (f_stats.get("warnings") or []))

    formal_errs, formal_warns, clarity_warns, bridged = [("MISSING_INPUT_TEX", f"{rel}: unresolved \\input{{{ref}}}") for rel, ref in missing_tex], [], [], 0
    for dst, raw_list in ((formal_errs, pg_errs), (formal_warns, pg_warns)):
        for item in raw_list:
            if item.startswith("gate: narrative:"): bridged += 1
            elif item.startswith("gate: clarity "): clarity_warns.append(("CLARITY-LONG-SENTENCE", item[6:]))
            else: dst.append((_extract_code(item, "FORMAL-CHECK"), item))
    if bridged:
        deduped.append({"code": "GATE-NARRATIVE-BRIDGE", "dropped_from": "formal_integrity", "canonical_owner": "prose_ai_flavor+table_exhibit_parity", "count": bridged})

    la_root, la_tex, la_log, la_pdf = doc_layout._discover_inputs(t_res if (single_file and t_res.is_file()) else paper_root, [main_tex] if (main_tex and not single_file) else None, None, None)
    la_scan_files = la_tex if (single_file and t_res.is_file()) else list(dict.fromkeys([*(p for _, p, _ in active_files), *la_tex]))
    la_raw: list[dict[str, Any]] = []
    if la_log and la_log.is_file(): la_raw.extend(doc_layout.parse_tex_log(la_log.read_text(encoding="utf-8", errors="replace")))
    if la_scan_files: la_raw.extend(doc_layout.scan_tex_sources(la_scan_files, venue=eff_venue, root=la_root))
    if la_pdf and la_pdf.is_file():
        la_raw.extend(doc_layout.audit_pdf(la_pdf, venue=eff_venue, page_limit=cfg.get("page_limit"), root=la_root))
        la_raw.extend(doc_layout.audit_pdf_hygiene(la_pdf, venue=eff_venue, root=la_root))
    _uk = lambda items: {(m.group(1) or m.group(2) or "").strip() for _, msg in items for m in re.finditer(r"\\(?:ref|cite)\{([^}]+)\}|`([^`']+)[`']", msg)}
    formal_missing = _uk([x for x in formal_errs if x[0] in ("MISSING-REF", "MISSING-CITE")])
    layout_errs, layout_warns, undef_dedup, root_res, name_to_rels = [], [], 0, paper_root.resolve(), {}
    for rel, fp, _ in active_files: name_to_rels.setdefault(fp.name, []).append(rel)
    for f in la_raw:
        kind, raw_f = str(f.get("kind") or "LAYOUT").strip().upper(), str(f.get("file", "") or "").replace("\\", "/").lstrip("./")
        if raw_f and Path(raw_f).is_absolute():
            try: raw_f = Path(raw_f).resolve().relative_to(root_res).as_posix()
            except (OSError, ValueError): pass
        elif raw_f and "/" not in raw_f and len(name_to_rels.get(raw_f, ())) == 1: raw_f = name_to_rels[raw_f][0]
        loc = f"{raw_f}:{f['line']}" if f.get("line") else raw_f
        msg = f"{loc} {f.get('message', '')}".strip()
        if kind == "UNDEFINED_REF" and formal_missing and (_uk([(kind, msg)]) & formal_missing): undef_dedup += 1; continue
        (layout_errs if str(f.get("severity") or "").lower() == "error" else layout_warns).append((kind, msg))
    if undef_dedup:
        deduped.append({"code": "UNDEFINED_REF", "dropped_from": "layout_geometry", "canonical_owner": CANONICAL_OWNER["UNDEFINED_REF"], "canonical_code": "MISSING-REF", "count": undef_dedup})

    rb_files = {m.split(":", 1)[0].split(" ", 1)[0] for c, m in (*layout_errs, *layout_warns) if c == "SHRINK_RESIZEBOX"}
    n_layout_rb = sum(1 for c, _ in (*layout_errs, *layout_warns) if c == "SHRINK_RESIZEBOX")
    lbl_to_file = {lm.group(1).strip(): rel for rel, _, txt in active_files for lm in _LABEL_RE.finditer(tex_parse.strip_tex_comments(txt))}
    main_rel = active_files[0][0] if active_files else (main_tex.name if main_tex else "main.tex")
    narr = audit_claims.check_narrative_texts([(main_rel, expanded_text)], cfg=cfg) if active_files else {"errors": [], "warnings": []}
    prose_errs, prose_warns, table_errs, table_warns = [], [], [], []
    for is_err, raw_list in ((True, narr.get("errors") or []), (False, narr.get("warnings") or [])):
        for item in raw_list:
            code = _extract_code(item, "NARR-CHECK")
            if code == "TAB-RESIZEBOX-CRAM":
                n_cram = int(mc.group(1)) if (mc := re.search(r"\b(\d+)\s+table\(s\)", item)) else 1
                deduped.append({"code": "TAB-RESIZEBOX-CRAM", "dropped_from": "table_exhibit_parity", "canonical_owner": CANONICAL_OWNER["TAB-RESIZEBOX-CRAM"], "canonical_code": "SHRINK_RESIZEBOX", "count": n_cram})
                for lbl in re.findall(r"([A-Za-z0-9_:#.-]+)\s*\(\d+\s+cols\)", item):
                    if not lbl.startswith("table#") and lbl in lbl_to_file and lbl_to_file[lbl] not in rb_files:
                        layout_warns.append(("SHRINK_RESIZEBOX", f"{lbl_to_file[lbl]} {lbl}: {item}".strip())); rb_files.add(lbl_to_file[lbl]); n_layout_rb += 1
                while n_layout_rb < n_cram: layout_warns.append(("SHRINK_RESIZEBOX", item)); n_layout_rb += 1
                continue
            is_tab = code in _TABLE_PARITY_EXACT or code.startswith(_TABLE_PARITY_PREFIXES)
            ((table_errs if is_err else table_warns) if is_tab else (prose_errs if is_err else prose_warns)).append((code, item))

    pc_res = audit_prose.check_prose(expanded_text, venue=eff_venue if eff_venue in ("acl", "icml", "neurips", "cvpr", "jmlr") else "auto")
    rhythm_files: set[str] = set()
    for f in pc_res.get("findings") or []:
        code, cnt = str(f.get("code") or "PLAIN-CHECK").strip().upper(), max(1, int(f.get("count") or 1))
        samples, bucket = [s for s in (f.get("samples") or []) if isinstance(s, dict)], (prose_errs if f.get("severity") == "blocker" else prose_warns)
        for idx in range(cnt):
            s = samples[idx] if idx < len(samples) else {}
            ln = int(s.get("line") or f.get("line") or 1)
            if code == "RHYTHM-LONG-RUN":
                for off in (0, -1, 1, -2, 2):
                    if 0 <= (ln - 1 + off) < len(line_owners) and line_owners[ln - 1 + off]: rhythm_files.add(line_owners[ln - 1 + off]); break
            snip = str(s.get("snippet") or f.get("prefer") or "").strip()[:80]
            bucket.append((code, f"L{ln}: {snip}" if idx < len(samples) else f"L{ln}#{idx + 1}: {snip}"))
    if clarity_warns:
        kept_c, ded_c = [], 0
        for code, msg in clarity_warns:
            c_rel = cm.group(1).strip() if (cm := re.match(r"^clarity\s+([^:]+):", msg)) else ""
            if rhythm_files and (c_rel in rhythm_files or (single_file and len(active_files) == 1)): ded_c += 1
            else: kept_c.append((code, msg))
        if ded_c:
            deduped.append({"code": "CLARITY-LONG-SENTENCE", "dropped_from": "prose_ai_flavor", "canonical_owner": CANONICAL_OWNER["CLARITY-LONG-SENTENCE"], "canonical_code": "RHYTHM-LONG-RUN", "count": ded_c})
        prose_warns.extend(kept_c)

    dims: dict[str, dict[str, Any]] = {
        "formal_integrity": _bucket_dim(formal_errs, formal_warns), "prose_ai_flavor": _bucket_dim(prose_errs, prose_warns),
        "table_exhibit_parity": _bucket_dim(table_errs, table_warns),
        "layout_geometry": _bucket_dim(layout_errs, layout_warns, extra={"pdf": str(la_pdf) if la_pdf else None}),
        "figure_craft": _run_figure_craft(paper_root, active_files),
        "simulated_review": _bucket_dim([], [], status_override="SKIPPED", extra={"mode": "skipped"}),
    }
    report: dict[str, Any] = {
        "target": str(t_res), "paper_root": str(paper_root), "main_tex": str(main_tex) if main_tex else None, "single_file": bool(single_file),
        "venue": eff_venue, "active_tex_files": [rel for rel, _, _ in active_files], "overall_status": _compute_overall_status(dims),
        "dimensions": dims, "conflicts_deduped": deduped, "canonical_owner": CANONICAL_OWNER,
        "factual_anchors": extract_factual_anchors(active_files, expanded_text=expanded_text),
    }
    if prepare_review or with_review:
        dry_run = bool(prepare_review)
        aud_blk = review_core.format_audit_summary(format_compact_scorecard(report))
        with tempfile.TemporaryDirectory(prefix="rds_suite_rev_") as td:
            rev = review_panel.run_closeread((t_res if single_file else (main_tex or paper_root)), out_dir=Path(td), venue=eff_venue.upper(), dry_run=dry_run, runner=review_runner, audit_summary=aud_blk, single_file=single_file)
        rev_errs, rev_warns = [], []
        if not dry_run:
            if rev.get("failed_sections", 0) > 0: rev_errs.append(("CLOSEREAD-SECTION-ERROR", f"{rev['failed_sections']} section(s) failed close-read"))
            for d in rev.get("defects") or []:
                (rev_errs if d.get("severity") in ("fatal", "critical", "major") else rev_warns).append((f"CLOSEREAD-{str(d.get('defect_class') or 'other').upper()}", f"{d.get('section', '')}: {d.get('issue', '')}"))
            if rev.get("aggregated_blocker") and not rev_errs: rev_errs.append(("CLOSEREAD-AGGREGATED-BLOCKER", str(rev["aggregated_blocker"].get("issue") or "")))
        dims["simulated_review"] = _bucket_dim(
            rev_errs, rev_warns, status_override=("PREPARED" if dry_run else None),
            extra={
                "mode": "closeread_prepare" if dry_run else "closeread", "total_sections": rev.get("total_sections", 0),
                "manuscript_chars": rev.get("manuscript_chars", 0), "covered_chars": rev.get("covered_chars", 0),
                "truncated": bool(rev.get("truncated", False)), "audit_summary_embedded": bool(rev.get("audit_summary_embedded", False)),
                "audit_summary_chars": int(rev.get("audit_summary_chars") or 0), "audit_summary": aud_blk, "sources": rev.get("sources") or [],
            },
        )
        report["overall_status"] = _compute_overall_status(dims)
    return report


def build_snapshot(report: dict[str, Any]) -> dict[str, Any]:
    snap_keys = ("status", "errors", "warnings", "codes", "code_counts", "error_counts", "warning_counts", "error_signatures", "warning_signatures", "code_fingerprints")
    dims_snap = {n: {k: report["dimensions"][n][k] for k in snap_keys} for n in DIMENSIONS}
    return {"schema_version": 2, "paper_root": report["paper_root"], "venue": report["venue"], "overall_status": report["overall_status"],
            "active_tex_files": list(report["active_tex_files"]), "dimensions": dims_snap,
            "code_fingerprints": {n: list(dims_snap[n]["code_fingerprints"]) for n in DIMENSIONS}, "factual_anchors": report["factual_anchors"]}


def validate_baseline_snapshot(baseline: Any) -> str | None:
    _nni = lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0
    _cmap = lambda m: isinstance(m, dict) and all(isinstance(k, str) and _nni(v) for k, v in m.items())
    _slist = lambda xs: isinstance(xs, list) and all(isinstance(x, str) for x in xs)
    if not isinstance(baseline, dict) or not baseline: return "baseline snapshot must be a non-empty JSON object"
    if not isinstance(dims := baseline.get("dimensions"), dict) or not dims: return "baseline snapshot missing `dimensions`"
    for name in DIMENSIONS:
        if not isinstance(d := dims.get(name), dict): return f"baseline missing dimension `{name}`"
        if any(not _nni(d.get(fk)) for fk in ("errors", "warnings")): return f"invalid counts in `{name}`"
        if any(d.get(ck) is not None and not _cmap(d.get(ck)) for ck in ("code_counts", "error_counts", "warning_counts")): return f"invalid count map in `{name}`"
        for sk, pfx in (("error_signatures", "E:"), ("warning_signatures", "W:")):
            if (sm := d.get(sk)) is not None and not (_cmap(sm) and all(k.startswith(pfx) and "|" in k[2:] and bool(k[2:].split("|", 1)[0].strip()) for k in sm)):
                return f"invalid `{sk}` in `{name}`"
    if not isinstance(anc := baseline.get("factual_anchors"), dict): return "baseline missing `factual_anchors`"
    if any(not _slist(anc.get(k)) for k in ("labels", "cites", "refs")) or not _cmap(anc.get("section_numeric_anchors")) or not _nni(anc.get("total_numeric_anchors")):
        return "invalid `factual_anchors` fields"
    if anc.get("table_and_appendix_numeric_anchors") is not None and not _nni(anc.get("table_and_appendix_numeric_anchors")):
        return "invalid `factual_anchors.table_and_appendix_numeric_anchors`"
    for mk in ("cite_counts", "numeric_values", "table_numeric_values", "abstract_numeric_values", "table_and_appendix_numeric_values"):
        if anc.get(mk) is not None and not _cmap(anc.get(mk)):
            return f"invalid `factual_anchors.{mk}`"
    if (sv := anc.get("section_numeric_values")) is not None:
        if not isinstance(sv, dict) or not all(isinstance(k, str) and _cmap(v) for k, v in sv.items()):
            return "invalid `factual_anchors.section_numeric_values`"
    return None


def _explained_by_rounding(old_tok: str, pool: set[str]) -> bool:
    if not pool or (p_old := audit_behavior._parse_num_token(old_tok)) is None: return False
    v_old, dec_old, pct_old = p_old
    for cand in pool:
        if (p_new := audit_behavior._parse_num_token(cand)) is None: continue
        v_new, dec_new, pct_new = p_new
        scales = [1.0] + ([100.0] if abs(v_old) <= 1.0 and dec_old >= 2 and (pct_new or abs(v_new) > 1.0) else []) + ([0.01] if pct_old and not pct_new and dec_new >= 2 and abs(v_new) <= 1.0 else [])
        if any(abs(v_old * sc - v_new) <= 0.5 * (10.0 ** (-dec_new)) + 1e-9 for sc in scales): return True
    return False


def diff_against_baseline(current_report: dict[str, Any], baseline: dict[str, Any], *, allow_anchor_drop: bool = False, stage: str = "language") -> dict[str, Any]:
    if err := validate_baseline_snapshot(baseline): raise ValueError(err)
    eff_stage = (stage or "language").strip().lower()
    if eff_stage not in ("language", "story"): raise ValueError(f"unknown diff stage {stage!r}")
    regressions, advisories, fixed_codes, introduced_codes, dim_deltas = [], [], [], [], {}
    base_dims, total_err_delta = baseline["dimensions"], 0
    for name in DIMENSIONS:
        cur, base = current_report["dimensions"][name], base_dims[name]
        if name == "simulated_review":
            if cur.get("status") in ("SKIPPED", "PREPARED"): continue
            if base.get("status") in ("SKIPPED", "PREPARED"):
                if cur.get("status") == "FAIL" or int(cur.get("errors") or 0) > 0:
                    regressions.append({"kind": "UNBASELINED_REVIEW_FAIL", "dimension": name, "delta_errors": int(cur["errors"]), "new_codes": sorted(cur.get("error_counts") or {}), "message": f"simulated_review: FAIL ({cur['errors']} error(s))"})
                continue
        d_err, d_warn = int(cur["errors"]) - int(base["errors"]), int(cur["warnings"]) - int(base["warnings"])
        total_err_delta += d_err
        cur_ec, base_ec = dict(cur.get("error_counts") or {}), dict(base.get("error_counts") or {})
        cur_wc, base_wc = dict(cur.get("warning_counts") or {}), dict(base.get("warning_counts") or {})
        if not cur_ec and not cur_wc and cur.get("code_counts"): cur_wc = dict(cur["code_counts"])
        if not base_ec and not base_wc and base.get("code_counts"): base_wc = dict(base["code_counts"])
        new_e, inc_e, dec_e = sorted(set(cur_ec) - set(base_ec)), sorted(c for c in set(cur_ec) & set(base_ec) if cur_ec[c] > base_ec[c]), sorted(c for c in set(base_ec) if cur_ec.get(c, 0) < base_ec[c])
        new_w, inc_w, dec_w = sorted(set(cur_wc) - set(base_wc)), sorted(c for c in set(cur_wc) & set(base_wc) if cur_wc[c] > base_wc[c]), sorted(c for c in set(base_wc) if cur_wc.get(c, 0) < base_wc[c])
        cur_es, base_es, cur_ws, base_ws = dict(cur.get("error_signatures") or {}), dict(base.get("error_signatures") or {}), dict(cur.get("warning_signatures") or {}), dict(base.get("warning_signatures") or {})
        swap_e = sorted(s for s, n in cur_es.items() if n > int(base_es.get(s, 0))) if base_es else []
        swap_w = sorted(s for s, n in cur_ws.items() if n > int(base_ws.get(s, 0))) if base_ws else []
        fix_s = [s for s, n in base_es.items() if int(cur_es.get(s, 0)) < n] + [s for s, n in base_ws.items() if int(cur_ws.get(s, 0)) < n]
        _sc = lambda xs: sorted({s.split(":", 1)[1].split("|", 1)[0] for s in xs})
        fixed_codes.extend(f"{name}:{c}" for c in sorted(set(dec_e) | set(dec_w) | set(_sc(fix_s))))
        introduced_codes.extend(f"{name}:{c}" for c in sorted(set(new_e) | set(inc_e) | set(new_w) | set(inc_w) | set(_sc(swap_e)) | set(_sc(swap_w))))
        dim_deltas[name] = {"delta_errors": d_err, "delta_warnings": d_warn, "new_error_codes": new_e, "new_warning_codes": new_w, "increased_codes": sorted(set(inc_e) | set(inc_w)), "fixed_codes": sorted(set(dec_e) | set(dec_w) | set(_sc(fix_s)))}
        if d_err > 0 or new_e or inc_e or swap_e:
            regressions.append({"kind": "ERROR_REGRESSION", "dimension": name, "delta_errors": d_err, "new_codes": new_e or _sc(swap_e), "message": f"{name}: errors regressed {base['errors']} -> {cur['errors']}"})
        if d_warn > 0 or new_w or inc_w or swap_w:
            (advisories if eff_stage == "story" else regressions).append({"kind": "WARNING_REGRESSION", "dimension": name, "delta_warnings": d_warn, "new_codes": new_w or _sc(swap_w), "message": f"{name}: warnings regressed {base['warnings']} -> {cur['warnings']}"})
    if eff_stage == "story" and (total_err_delta >= 0 or any(r["kind"] == "ERROR_REGRESSION" for r in regressions)):
        regressions.extend(a for a in advisories if a["kind"] == "WARNING_REGRESSION")
        advisories = [a for a in advisories if a["kind"] != "WARNING_REGRESSION"]
    if fixed_codes and ((introduced_codes and eff_stage != "story") or any(r["kind"] in ("ERROR_REGRESSION", "WARNING_REGRESSION") for r in regressions)):
        regressions.append({"kind": "METRIC_TRADEOFF_REGRESSION", "fixed": fixed_codes, "introduced": introduced_codes, "message": f"METRIC_TRADEOFF_REGRESSION: fixed [{', '.join(fixed_codes[:6])}] but introduced [{', '.join(introduced_codes[:6])}]"})
    base_anc, cur_anc, anc_dest = baseline["factual_anchors"], current_report["factual_anchors"], (advisories if allow_anchor_drop else regressions)
    for fld, kind in (("labels", "ANCHOR_LABEL_DROP"), ("refs", "ANCHOR_REF_DROP")):
        if dropped := sorted(set(base_anc.get(fld) or []) - set(cur_anc.get(fld) or [])):
            anc_dest.append({"kind": kind, "dropped": dropped, "message": f"{kind}: {len(dropped)} {fld} disappeared: {', '.join(dropped[:8])}"})
    base_cc, cur_cc = dict(base_anc.get("cite_counts") or {}), dict(cur_anc.get("cite_counts") or {})
    if eff_stage != "story" and base_cc:
        if dropped_c := [f"{k} ({n}->{cur_cc.get(k, 0)})" for k, n in sorted(base_cc.items()) if int(cur_cc.get(k, 0)) < int(n)]:
            anc_dest.append({"kind": "ANCHOR_CITE_DROP", "dropped": dropped_c, "message": f"ANCHOR_CITE_DROP: {', '.join(dropped_c[:8])}"})
    elif dropped_cs := sorted(set(base_anc.get("cites") or base_cc.keys()) - set(cur_anc.get("cites") or cur_cc.keys())):
        anc_dest.append({"kind": "ANCHOR_CITE_DROP", "dropped": dropped_cs, "message": f"ANCHOR_CITE_DROP: {', '.join(dropped_cs[:8])}"})
    base_secs, cur_secs = dict(base_anc["section_numeric_anchors"]), dict(cur_anc["section_numeric_anchors"])
    base_sv, cur_sv = dict(base_anc.get("section_numeric_values") or {}), dict(cur_anc.get("section_numeric_values") or {})
    base_tot, cur_tot = int(base_anc["total_numeric_anchors"]), int(cur_anc["total_numeric_anchors"])
    tab_app_gain = int(cur_anc.get("table_and_appendix_numeric_anchors") or 0) - int(base_anc.get("table_and_appendix_numeric_anchors") or 0)
    base_vals, cur_vals = dict(base_anc.get("numeric_values") or {}), dict(cur_anc.get("numeric_values") or {})
    base_tv, cur_tv = dict(base_anc.get("table_numeric_values") or {}), dict(cur_anc.get("table_numeric_values") or {})
    base_av, cur_av = dict(base_anc.get("abstract_numeric_values") or {}), dict(cur_anc.get("abstract_numeric_values") or {})
    base_tav, cur_tav = dict(base_anc.get("table_and_appendix_numeric_values") or {}), dict(cur_anc.get("table_and_appendix_numeric_values") or {})
    tav_gain = {v: max(0, int(cn) - int(base_tav.get(v, 0))) for v, cn in cur_tav.items()}
    total_drop, num_drops = base_tot - cur_tot, []
    for s, bn in sorted(base_secs.items()):
        if s == "abstract" or bn < 4 or (cn := int(cur_secs.get(s, 0))) >= bn * 0.5: continue
        if s in base_sv:
            cs = cur_sv.get(s) or {}
            matched = sum(min(int(bv) - int(cs.get(v, 0)), tav_gain.get(v, 0) + (1 if int(cur_tv.get(v, 0)) > 0 else 0))
                          for v, bv in base_sv[s].items() if int(cs.get(v, 0)) < int(bv))
            if matched < (bn - cn) * 0.5: num_drops.append(f"{s} ({bn}->{cn})")
        elif tab_app_gain < (bn - cn) * 0.5 and total_drop > (bn - cn) * 0.35: num_drops.append(f"{s} ({bn}->{cn})")
    body_non_abs = {v for s, m in cur_sv.items() if s != "abstract" for v, c in m.items() if int(c) > 0}
    if (bn_abs := int(base_secs.get("abstract") or 0)) >= 1:
        cn_abs = int(cur_secs.get("abstract") or 0)
        abs_in_tab = sum(min(int(bv) - int(cur_av.get(v, 0)), int(cur_tav.get(v, 0)) + int(cur_tv.get(v, 0)))
                         for v, bv in base_av.items() if int(cur_av.get(v, 0)) < int(bv) and (tav_gain.get(v, 0) > 0 or v in body_non_abs)) if base_av else 0
        abs_reloc = abs_in_tab if eff_stage == "story" else (sum(min(int(bv) - int(cur_av.get(v, 0)), tav_gain.get(v, 0))
                                                                 for v, bv in base_av.items() if int(cur_av.get(v, 0)) < int(bv)) if base_av else tab_app_gain)
        if (eff_stage != "story" and cn_abs == 0) or (cn_abs < bn_abs * 0.5 and abs_reloc < (bn_abs - cn_abs)): num_drops.insert(0, f"abstract ({bn_abs}->{cn_abs})")
    if not num_drops and base_tot >= 10 and cur_tot < base_tot * 0.70: num_drops.append(f"total ({base_tot}->{cur_tot})")
    if num_drops:
        anc_dest.append({"kind": "NUMERIC_ANCHOR_DROP", "sections": num_drops, "baseline_total": base_tot, "current_total": cur_tot,
                         "message": f"NUMERIC_ANCHOR_DROP: sharp numeric anchor loss without table/appendix relocation: {', '.join(num_drops[:6])}"})

    cur_pool = {k for k, n in cur_vals.items() if int(n) > 0}
    mut_reasons: list[str] = [f"table:{v} ({n}->{cur_tv.get(v, 0)})" for v, n in sorted(base_tv.items()) if int(cur_tv.get(v, 0)) < int(n)][:6]
    abs_muts = [f"abstract:{v} ({n}->{cur_av.get(v, 0)})" for v, n in sorted(base_av.items())
                if int(cur_av.get(v, 0)) < int(n) and not _explained_by_rounding(v, {k for k, c in cur_av.items() if int(c) > 0})
                and not (eff_stage == "story" and (int(cur_tv.get(v, 0)) > 0 or int(cur_tav.get(v, 0)) > 0) and (tav_gain.get(v, 0) > 0 or v in body_non_abs))]
    mut_reasons.extend(abs_muts[:4])
    if base_vals and (vanished := [v for v in sorted(base_vals) if int(cur_vals.get(v, 0)) == 0 and not _explained_by_rounding(v, cur_pool)]):
        mut_reasons.extend(f"vanished:{v}" for v in vanished[:6])
    if base_sv:
        tav_credit = dict(tav_gain)
        for s, bs in sorted(base_sv.items()):
            if s == "abstract": continue
            cs = cur_sv.get(s) or {}
            sec_added = {v: int(cn) - int(bs.get(v, 0)) for v, cn in cs.items() if int(cn) > int(bs.get(v, 0))}
            sec_pool = {k for k, c in cs.items() if int(c) > 0}
            for v, bn_v in sorted(bs.items()):
                if (cn_v := int(cs.get(v, 0))) >= int(bn_v) or _explained_by_rounding(v, sec_pool): continue
                drop = int(bn_v) - cn_v
                if not (s == "appendix_lead" or s.startswith("app:")) and tav_credit.get(v, 0) >= drop: tav_credit[v] -= drop; continue
                in_tab = int(cur_tv.get(v, 0)) > 0 and int(cur_tv.get(v, 0)) >= int(base_tv.get(v, 0))
                if (sec_added and not (eff_stage == "story" and in_tab)) or (not in_tab and int(cur_vals.get(v, 0)) < int(base_vals.get(v, 0))):
                    mut_reasons.append(f"section:{s}:{v} ({bn_v}->{cn_v})")
    elif base_vals and not mut_reasons:
        dec_v = [v for v, n in sorted(base_vals.items()) if int(cur_vals.get(v, 0)) < int(n)]
        new_v = [v for v, n in sorted(cur_vals.items()) if int(n) > int(base_vals.get(v, 0))]
        if dec_v and new_v and not all(tav_gain.get(v, 0) >= int(base_vals[v]) - int(cur_vals.get(v, 0)) for v in dec_v):
            mut_reasons.append(f"mutated:{','.join(dec_v[:4])}->{','.join(new_v[:4])}")
    if mut_reasons:
        anc_dest.append({"kind": "NUMERIC_VALUE_MUTATION", "mutations": mut_reasons[:10],
                         "message": f"NUMERIC_VALUE_MUTATION: numeric value drift/drop without relocation: {', '.join(mut_reasons[:6])}"})
    return {"regression_free": not regressions, "exit_code": 0 if not regressions else 1, "allow_anchor_drop": bool(allow_anchor_drop),
            "fixed_codes": fixed_codes, "introduced_codes": introduced_codes, "dimension_deltas": dim_deltas, "regressions": regressions, "advisories": advisories}


def format_compact_scorecard(report: dict[str, Any], diff_res: dict[str, Any] | None = None) -> str:
    lines = [f"PAPER_SUITE [{report['overall_status']}] root={Path(report['paper_root']).name} venue={report['venue']} files={len(report['active_tex_files'])} deduped={len(report['conflicts_deduped'])}"]
    for name in DIMENSIONS:
        d = report["dimensions"][name]
        lines.append(f"  - {name:21s}: {d['status']:8s} E={d['errors']:<3d} W={d['warnings']:<3d}" + (f" [{', '.join(d['codes'][:6])}]" if d["codes"] else ""))
    anc = report["factual_anchors"]
    lines.append(f"  anchors: labels={len(anc['labels'])} cites={len(anc['cites'])} refs={len(anc['refs'])} nums={anc['total_numeric_anchors']}")
    if diff_res is not None:
        tag = "REGRESSION_FREE" if diff_res["regression_free"] else "REGRESSION_DETECTED"
        lines.extend([f"DIFF_BASELINE [{tag}] regressions={len(diff_res['regressions'])} fixed={len(diff_res['fixed_codes'])}",
                      *(f"  FAIL: {r['message']}" for r in diff_res["regressions"][:8]), *(f"  NOTE: {a['message']}" for a in diff_res["advisories"][:4])])
    return "\n".join(lines) + "\n"


def _mod(name: str) -> Any:
    """Resolve legacy script short names to canonical v8 modules for compatibility tests."""
    mapping = {
        "rds_workspace": "rds.kernel.workspace", "paper_gate": "rds.doc.gate",
        "layout_audit": "rds.doc.layout", "audit_figure_taste": "rds.doc.fig_audit",
        "plain_check": "rds.doc.audit_plain", "paper_narrative_checks": "rds.doc.audit_narrative",
        "manuscript_formal": "rds.doc.audit_claims", "review_panel": "rds.doc.review_panel",
    }
    return __import__(mapping.get(name, f"rds.doc.{name}"), fromlist=["*"])


def main(argv: list[str] | None = None) -> int:
    return int(__import__("rds.doc.cli", fromlist=["main_paper_audit"]).main_paper_audit(argv) or 0)
