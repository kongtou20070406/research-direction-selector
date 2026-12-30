"""Unified deterministic post-edit & milestone gate for LaTeX manuscripts (0 LLM tokens).

Consolidates term/acronym autofix, ref/label/cite/equation checks, process-leak scanning,
bilingual narrative & clarity advisories, archive leak scanning, rebuttal QA, LaTeX compile,
PDF layout audit, BibTeX verification, polish fact-lock, and formal theory checks.
"""

from __future__ import annotations

import argparse, datetime as _dt, json, re, shutil, subprocess, sys, tarfile, zipfile
from dataclasses import dataclass, field
from pathlib import Path

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
LAYOUT_SCRIPTS = REPO_ROOT / "skills" / "latex-typeset" / "scripts"
for _p in (str(HERE), str(LAYOUT_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import latex_text, manuscript_formal, paper_narrative_checks, polish_diff, process_leak  # noqa: E402, E401

_LABEL_RE = re.compile(r"\\label\s*\{([^}]+)\}")
_REF_RE = re.compile(r"\\(?:ref|eqref|autoref|cref|Cref|pageref|subref)\*?\s*\{([^}]+)\}")
_SORRY_RE = re.compile(r"%\s*gate-sorry\b(.*)$", re.M | re.I)
_PRIVATE_BUNDLE_RE = re.compile(r"(?:^|/)(?:\.git|\.gate_cache|__pycache__|notes|scratch|private_refs)/|\.(?:pyc|bak|tmp|log|aux|out|toc)$", re.I)
_LOCAL_PATH_RE = re.compile(
    r"[A-Za-z]:[/\\](?:Users|Myfile|ALL IN AI)"
    r"|(?<![A-Za-z0-9:/])/" + r"(?:Users|home|private/tmp|tmp|var/folders)/[A-Za-z0-9_.-]+/"
)
_URL_LINE_RE = re.compile(r"https?://\S+")
_CAPTION_START_RE = re.compile(r"\\caption(?:\[[^\]]*\])?\{")
_TABULAR_BLOCK_RE = re.compile(r"\\begin\{(tabular\*?|tabularx|tabulary|longtable)\}.*?\\end\{\1\}", re.S)
_SORRY_TOK_RE = re.compile(r"^\s*[:：]?\s*([A-Za-z][A-Za-z0-9_-]*)")
_ROW_END_BEFORE_PCT_RE = re.compile(r"\\\\(?:\*?\s*\[[^\]]*\])?\s*$")
_NON_PROSE_CMD_RE = re.compile(
    r"\\(?:includegraphics|label|(?:eq|auto|page|sub|name|v|[cC])?ref|[a-zA-Z]*cite[a-zA-Z]*|"
    r"input|include|bibliography|bibliographystyle|addbibresource|url|path|graphicspath|"
    r"documentclass|usepackage)\*?(?:\s*(?:\([^)]*\)|\[[^\]]*\]))*\s*\{(?:[^{}]|\{[^{}]*\})*\}"
    r"|\\href\s*\{(?:[^{}]|\{[^{}]*\})*\}"
    r"|\\[A-Za-z@]+\*?"
)


def _has_unmatched_close_brace(tail: str) -> bool:
    depth, i, n = 0, 0, len(tail)
    while i < n:
        ch = tail[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        depth += (ch == "{") - (ch == "}")
        if depth < 0:
            return True
        i += 1
    return False


def _mask_non_prose_for_fix(text: str) -> str:
    """Mask comments, verbatim/comment envs, paths, labels, refs, cites, URLs & macro names preserving offsets."""
    masked = latex_text._COMMENT_AND_VERB_RE.sub(lambda m: re.sub(r"[^\r\n]", " ", m.group(0)), latex_text.mask_tex_comments(text))
    return _NON_PROSE_CMD_RE.sub(lambda m: re.sub(r"[^\r\n]", " ", m.group(0)), masked)


def _sorry_check_token(tail: str) -> str:
    return m.group(1).lower() if (m := _SORRY_TOK_RE.match(tail or "")) else ""


def _find_unescaped_percent(line: str) -> int:
    """Return index of first unescaped `%` in a TeX line (ignoring `%` inside \\url/\\href/\\path), or -1."""
    sanitized, i = latex_text._URL_CMD_RE.sub(lambda m: " " * len(m.group(0)), line), 0
    while i < len(sanitized):
        if sanitized[i] == "\\":
            i += 2
            continue
        if sanitized[i] == "%":
            return i
        i += 1
    return -1


def check_tex_syntax_and_host_leaks(srcs: list[Src], rep: Report) -> None:
    """Hard-check unescaped `%` (digits/captions/tables) and host path leaks (including comments)."""
    for s in srcs:
        raw_lines, reported_pct = s.text.splitlines(), set()
        for lineno, raw in enumerate(raw_lines, 1):
            if m := _LOCAL_PATH_RE.search(_URL_LINE_RE.sub("", raw)):
                rep.errors.append(f"host-path-leak {s.rel}:{lineno}: {m.group(0)!r} (arXiv source bundles keep comments)")
        scan_text = latex_text.strip_comment_and_verbatim_envs(s.text, preserve_newlines=True)
        scan_lines = scan_text.splitlines()
        for start_pos, end_pos, _, _ in latex_text.extract_captions(scan_text):
            start_ln = _line_of(scan_text, start_pos)
            for off, raw in enumerate(scan_text[start_pos:end_pos].splitlines()):
                ln, idx = start_ln + off, _find_unescaped_percent(raw)
                if idx >= 0 and raw[:idx].strip() and ((idx > 0 and raw[idx - 1].isdigit()) or _has_unmatched_close_brace(raw[idx + 1 :])):
                    reported_pct.add(ln)
                    rep.errors.append(f"unescaped-percent {s.rel}:{ln} inside \\caption: {raw.strip()[:90]}")
        for tm in _TABULAR_BLOCK_RE.finditer(scan_text):
            start_ln = _line_of(scan_text, tm.start())
            for off, raw in enumerate(tm.group(0).splitlines()):
                ln = start_ln + off
                if ln in reported_pct:
                    continue
                idx = _find_unescaped_percent(raw)
                if idx < 0 or not raw[:idx].strip():
                    continue
                row_ended = bool(_ROW_END_BEFORE_PCT_RE.search(raw[:idx]))
                tail_has_cell = (not row_ended) and ("&" in raw[idx + 1 :] or "\\\\" in raw[idx + 1 :])
                if (idx > 0 and raw[idx - 1].isdigit()) or tail_has_cell:
                    reported_pct.add(ln)
                    rep.errors.append(f"unescaped-percent {s.rel}:{ln} inside tabular: {raw.strip()[:90]}")
        for lineno, raw in enumerate(scan_lines, 1):
            if lineno in reported_pct:
                continue
            idx = _find_unescaped_percent(raw)
            if idx > 0 and raw[:idx].strip() and raw[idx - 1].isdigit():
                snippet = raw[max(0, idx - 12) : idx + 18].strip()
                rep.errors.append(f"unescaped-percent {s.rel}:{lineno}: write '\\%' instead of bare '%' ({snippet})")


@dataclass
class Src:
    rel: str
    path: Path
    text: str
    orig: str


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    sorries: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)
    fixes: list[str] = field(default_factory=list)
    edits: list[dict] = field(default_factory=list)


def load_config(paper: Path, config_path: Path | None = None) -> dict:
    p = config_path or (paper / "paper_gate.json")
    if p.is_file():
        cfg = json.loads(p.read_text(encoding="utf-8-sig"))
        if isinstance(cfg, dict) and not _cfg_main(cfg): cfg["main"] = latex_text.default_main_tex(paper)
        return cfg
    return {"main": latex_text.default_main_tex(paper), "sources": ["*.tex", "sections*/*.tex"]}


def _cfg_main(cfg: dict) -> str:
    return str(cfg.get("main_tex") or cfg.get("main") or "").strip()


def load_sources(paper: Path, cfg: dict) -> list[Src]:
    patterns = cfg.get("sources") or ["*.tex", "sections*/*.tex"]
    picked = latex_text.select_active_tex_files(paper, patterns=patterns, main_tex=_cfg_main(cfg))
    return [Src(rel.as_posix(), p, txt, txt) for rel, p, txt in picked]


def check_single_tex_source(paper: Path, srcs: list[Src], cfg: dict, rep: Report, *, allow_sorry: bool) -> set[tuple[str, int]]:
    """Hard error when distinct EN and ZH .tex content coexist (preserves pure-ZH; strict bool/token deferrals)."""
    if cfg.get("allow_legacy_zh_tex") is True:
        return set()
    cfg_pats = [str(p) for p in (cfg.get("sources") or []) if isinstance(p, str) and p.strip()]
    patterns = list(dict.fromkeys([*cfg_pats, "**/*.tex"]))
    cands = [c for c in latex_text.discover_tex_candidates(paper, patterns) if "_easyread" not in c[0].parts[:-1]]
    en_rels = [rel.as_posix() for rel, _, _, role in cands if role == "en"]
    zh_rels = [rel.as_posix() for rel, _, _, role in cands if role == "zh"]
    if not (en_rels and zh_rels):
        return set()
    consumed: set[tuple[str, int]] = set()
    for s in srcs:
        for m in _SORRY_RE.finditer(s.text):
            if _sorry_check_token(m.group(1)) == "single_tex_source":
                consumed.add((s.rel, _line_of(s.text, m.start())))
    msg = (
        f"single_tex_source: parallel ZH LaTeX sources ({', '.join(zh_rels[:5])}) coexist with EN sources; "
        "keep EN .tex as sole source and use `rds bilingual` for Easy-Read ZH PDF "
        "(defer via `% gate-sorry: single_tex_source` or `allow_legacy_zh_tex: true`)"
    )
    if consumed and allow_sorry:
        rep.sorries.append(msg)
    else:
        rep.errors.append(msg)
    return consumed


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def fix_terms(srcs: list[Src], cfg: dict, rep: Report, apply_fix: bool) -> None:
    terms = cfg.get("terms") or {}
    if not isinstance(terms, dict):
        return
    for canonical, bad_list in terms.items():
        alts = [bad_list] if isinstance(bad_list, str) else list(bad_list or [])
        for bad in alts:
            if not bad or bad == canonical:
                continue
            pat = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(bad)}(?![A-Za-z0-9_-])")
            for s in srcs:
                masked = _mask_non_prose_for_fix(s.text)
                hits = list(pat.finditer(masked))
                if not hits:
                    continue
                for h in hits:
                    ln = _line_of(s.text, h.start())
                    rep.fixes.append(f"term {s.rel}:{ln} {bad!r} -> {canonical!r}")
                    rep.edits.append({"file": s.rel, "line": ln, "before": bad, "after": canonical})
                if apply_fix:
                    parts, last = [], 0
                    for h in hits:
                        parts.append(s.text[last : h.start()])
                        parts.append(canonical)
                        last = h.end()
                    parts.append(s.text[last:])
                    s.text = "".join(parts)


def check_refs_and_cites(paper: Path, srcs: list[Src], rep: Report) -> set[str]:
    labels: set[str] = set()
    cleaned = [(s, latex_text._strip_macro_defs(latex_text.strip_tex_comments(s.text), parameterized_only=True)) for s in srcs]
    for s, clean in cleaned:
        for m in _LABEL_RE.finditer(clean):
            lbl = m.group(1).strip()
            if lbl in labels:
                rep.errors.append(f"duplicate-label {s.rel}: \\label{{{lbl}}}")
            labels.add(lbl)
    for aux in paper.glob("*.aux"):
        for m in re.finditer(r"\\newlabel\{([^}]+)\}", aux.read_text(encoding="utf-8", errors="replace")):
            labels.add(m.group(1).strip())

    bib_keys: set[str] = set()
    for bib in paper.rglob("*.bib"):
        if latex_text.EXCLUDED_TEX_DIRS & set(bib.relative_to(paper).parts[:-1]):
            continue
        for m in re.finditer(r"@\w+\s*\{\s*([^,\s]+)\s*,", bib.read_text(encoding="utf-8-sig", errors="replace")):
            bib_keys.add(m.group(1).strip())

    for s, clean in cleaned:
        for m in _REF_RE.finditer(clean):
            for key in (x.strip() for x in m.group(1).split(",")):
                if key and key not in labels:
                    rep.errors.append(f"missing-ref {s.rel}:{_line_of(clean, m.start())} \\ref{{{key}}}")
        cites = sorted(set(latex_text.cite_keys(clean)))
        if cites and not bib_keys:
            rep.errors.append(f"missing-bib {s.rel}: {len(cites)} citation(s) ({', '.join(cites[:5])}) but no .bib entries found")
        elif bib_keys:
            for key in cites:
                if key not in bib_keys:
                    rep.errors.append(f"missing-cite {s.rel}: \\cite{{{key}}}")
    return labels


def check_prose_and_leaks(
    srcs: list[Src], cfg: dict, rep: Report, *, allow_sorry: bool, consumed_sorries: set[tuple[str, int]] | None = None,
    paper_dir: Path | None = None,
) -> None:
    """Run process-leak SSOT, gate-sorry markers, and advisory bilingual narrative/clarity checks."""
    allow_pats = [re.compile(p) for p in (cfg.get("process_leak_allow") or []) if isinstance(p, str)]
    ext_used = consumed_sorries or set()
    for s in srcs:
        sorry_map = {_line_of(s.text, m.start()): m.group(1).strip() for m in _SORRY_RE.finditer(s.text)}
        used_sorry: set[int] = set()
        for hit in process_leak.find_latex_process_leaks(s.text):
            sent = str(hit.get("sentence") or "")
            if any(p.search(sent) for p in allow_pats):
                continue
            ln = int(hit.get("line") or 0)
            kind = str(hit.get("kind") or "leak")
            desc = f"process {s.rel}:{ln}: [{kind}] {sent[:110]}"
            s_ln = ln if ln in sorry_map else ((ln - 1) if (ln - 1) in sorry_map else None)
            if s_ln is not None:
                used_sorry.add(s_ln)
                reason = sorry_map[s_ln]
                msg = f"{desc} ({reason})" if reason else desc
                (rep.sorries if allow_sorry else rep.errors).append(msg)
            else:
                rep.errors.append(desc)
        for ln, reason in sorted(sorry_map.items()):
            if ln in used_sorry or (s.rel, ln) in ext_used:
                continue
            msg = f"gate-sorry {s.rel}:{ln} {reason}"
            (rep.sorries if allow_sorry else rep.errors).append(msg)

        clean = latex_text._strip_macro_defs(latex_text.strip_tex_comments(s.text))
        plain = latex_text.latex_to_text(clean)
        sents = [x.strip() for x in re.split(r"[.!?。！？]+\s*", plain) if len(x.strip()) >= 12]
        if sents:
            lengths = sorted(len(x) for x in sents)
            p90 = lengths[int(0.9 * (len(lengths) - 1))]
            if p90 > 260:
                rep.warnings.append(
                    f"clarity {s.rel}: p90 sentence length={p90} chars "
                    "(split clauses or move Method/rebuttal details to later sections; never squeeze by deleting definitions/subjects)"
                )

    for ch in process_leak.find_codename_leaks([(s.rel, s.text) for s in srcs]):
        rep.warnings.append(f"codename-leak {ch['file']}:{ch['line']}: [{ch['kind']}] {ch['token']!r} (replace internal codename or define in Method)")
    if paper_dir is not None and paper_dir.is_dir() and all(s.text == s.orig for s in srcs):
        narr = paper_narrative_checks.check_paper_dir(paper_dir, cfg=cfg)
    else:
        narr = paper_narrative_checks.check_narrative_texts([(s.rel, s.text) for s in srcs], cfg=cfg)
    rep.errors.extend(f"narrative: {e}" for e in narr["errors"])
    rep.warnings.extend(f"narrative: {w}" for w in narr["warnings"])
    try:
        scripts_dir = str(REPO_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import rds_causal_prefix as _rcp
        joined_tex = "\n\n".join(s.text for s in srcs)
        cp_res = _rcp.scan_causal_prefix_dag(joined_tex)
        for flt in cp_res["faults"]:
            rep.warnings.append(f"causal-prefix [{flt['code']}]: {flt['detail']}")
    except Exception:
        pass


def check_rebuttal_text(text: str, *, reviewer_quotes: list[str] | None = None) -> list[str]:
    """Deterministic rebuttal QA: non-empty responses, no placeholders, no process leaks, verbatim reviewer anchoring."""
    errs: list[str] = []
    if len(text.strip()) < 80:
        errs.append("rebuttal too short (<80 chars)")
    if re.search(r"\b(?:TODO|TBD|FIXME)\b|\?\?\?|待补", text):
        errs.append("rebuttal contains unresolved TODO/TBD/??? placeholder")
    for hit in process_leak.find_process_leaks(text, None):
        errs.append(f"rebuttal process leak ({hit.get('kind')}): {str(hit.get('sentence') or '')[:100]}")
    if _LOCAL_PATH_RE.search(text):
        errs.append("rebuttal leaks local filesystem path")
    if reviewer_quotes:
        norm_reb = " ".join(text.split()).lower()
        for idx, rq in enumerate(reviewer_quotes, 1):
            clean_rq = " ".join((rq or "").split()).strip()
            if clean_rq and clean_rq.lower() not in norm_reb:
                errs.append(f"REBUTTAL-UNANCHORED-QUOTE[#{idx}]: missing verbatim reviewer span `{clean_rq[:70]}`")
    return errs


def check_submission_archive(archive: Path) -> dict:
    """Scan a .zip or .tar.gz submission bundle in memory for forbidden files or local path leaks."""
    issues: list[str] = []
    names: list[str] = []

    def _inspect_bytes(name: str, raw: bytes) -> None:
        names.append(name)
        if _PRIVATE_BUNDLE_RE.search(name):
            issues.append(f"forbidden archive member: {name}")
        if name.lower().endswith((".tex", ".bib", ".sty", ".cls", ".txt", ".md")):
            txt = raw.decode("utf-8", errors="replace")
            if _LOCAL_PATH_RE.search(txt):
                issues.append(f"local path leak in {name}")

    if archive.suffix.lower() == ".zip":
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                if not info.is_dir():
                    _inspect_bytes(info.filename, zf.read(info))
    else:
        with tarfile.open(archive, "r:*") as tf:
            for mem in tf.getmembers():
                if mem.isfile():
                    f = tf.extractfile(mem)
                    _inspect_bytes(mem.name, f.read() if f else b"")
    return {"ok": not issues, "archive": str(archive), "files": len(names), "issues": issues}


def compile_paper(paper: Path, cfg: dict, rep: Report) -> bool:
    main_rel = _cfg_main(cfg) or "main.tex"
    main_path = paper / main_rel
    work_dir = main_path.parent if main_path.is_file() else paper
    tex_arg = main_path.name if main_path.is_file() else main_rel
    engine = cfg.get("engine") or ("xelatex" if tex_arg.endswith("_zh.tex") else "pdflatex")
    if not shutil.which(engine):
        rep.errors.append(f"compile: LaTeX engine {engine!r} not found on PATH")
        return False
    cmd = [engine, "-interaction=nonstopmode", "-halt-on-error", tex_arg]
    for step in range(2):
        proc = subprocess.run(cmd, cwd=work_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        if proc.returncode != 0:
            tail = "\n".join((proc.stdout or proc.stderr or "").splitlines()[-12:])
            rep.errors.append(f"compile ({engine} pass {step + 1}) failed: {tail[:300]}")
            return False
    return True


def save_autofixes(paper: Path, changed: list[Src], edits: list[dict]) -> Path:
    stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    bdir = paper / ".gate_cache" / f"autofix_{stamp}"
    bdir.mkdir(parents=True, exist_ok=True)
    for s in changed:
        dst = bdir / s.rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(s.orig, encoding="utf-8")
        s.path.write_text(s.text, encoding="utf-8")
    receipt = bdir / "edits.json"
    receipt.write_text(json.dumps(edits, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return receipt


def run_readonly_checks(paper: Path, *, no_sorry: bool = False) -> tuple[list[str], list[str], dict]:
    """Run read-only deterministic gate + formal checks for `rds verify` (shared SSOT with `run_gate`)."""
    paper = paper.resolve()
    cfg = load_config(paper)
    srcs, rep = load_sources(paper, cfg), Report()
    disc_tex = len([p for p in paper.rglob("*.tex") if ".gate_cache" not in p.parts])
    if not srcs:
        rep.errors.append(
            f"no LaTeX source files matched default scope under {paper} "
            f"(discovered {disc_tex} nested .tex; pass the manuscript dir or configure paper_gate.json)"
        )
    consumed_sorries = check_single_tex_source(paper, srcs, cfg, rep, allow_sorry=not no_sorry)
    check_refs_and_cites(paper, srcs, rep)
    check_tex_syntax_and_host_leaks(srcs, rep)
    check_prose_and_leaks(srcs, cfg, rep, allow_sorry=not no_sorry, consumed_sorries=consumed_sorries, paper_dir=paper)
    errors = [f"gate: {e}" for e in rep.errors]
    warnings = [f"gate: {w}" for w in rep.warnings]
    b_path, b_err = manuscript_formal.discover_bindings_path(paper, cfg=cfg)
    if b_err:
        errors.append(f"formal: {b_err}")
    f_errs, f_stats = manuscript_formal.verify_manuscript(paper, b_path, allow_placeholders=not no_sorry, no_sorry=no_sorry, sources=srcs)
    errors.extend(f"formal: {e}" for e in f_errs)
    warnings.extend(f"formal: {w}" for w in (f_stats.get("warnings") or []))
    f_stats = dict(f_stats)
    f_stats["checked_files"] = len(srcs)
    f_stats["discovered_tex"] = disc_tex
    return errors, warnings, f_stats


def run_gate(paper: Path, args: argparse.Namespace) -> int:
    paper = paper.resolve()
    cfg = load_config(paper, args.config)
    srcs = load_sources(paper, cfg)
    rep = Report()
    if not srcs:
        rep.errors.append(f"no LaTeX source files matched under {paper}")

    fix_terms(srcs, cfg, rep, apply_fix=bool(args.fix))
    changed = [s for s in srcs if s.text != s.orig]
    if args.fix and changed:
        receipt = save_autofixes(paper, changed, rep.edits)
        rep.infos.append(f"autofix applied {len(rep.edits)} edit(s) -> {receipt}")

    consumed_sorries = check_single_tex_source(paper, srcs, cfg, rep, allow_sorry=not args.no_sorry)
    check_refs_and_cites(paper, srcs, rep)
    check_tex_syntax_and_host_leaks(srcs, rep)
    check_prose_and_leaks(srcs, cfg, rep, allow_sorry=not args.no_sorry, consumed_sorries=consumed_sorries, paper_dir=paper)

    if args.no_sorry or args.milestone:
        b_path, b_err = manuscript_formal.discover_bindings_path(paper, cfg=cfg)
        if b_err:
            rep.errors.append(f"formal: {b_err}")
        f_errs, f_stats = manuscript_formal.verify_manuscript(paper, b_path, allow_placeholders=not args.milestone, no_sorry=bool(args.no_sorry), sources=srcs)
        rep.errors.extend(f"formal: {e}" for e in f_errs)
        rep.warnings.extend(f"formal: {w}" for w in (f_stats.get("warnings") or []))

    if (args.compile or (args.milestone and not args.no_compile)) and not rep.errors:
        compile_paper(paper, cfg, rep)

    if args.layout_check or args.render_pages or args.milestone:
        cfg_pdf_set, cfg_pdf = latex_text.resolve_cfg_pdf(paper, cfg=cfg)
        main_pdf = cfg_pdf if (cfg_pdf_set and cfg_pdf is not None) else (paper / (_cfg_main(cfg) or "main.tex")).with_suffix(".pdf")
        if not main_pdf.is_file():
            rep.errors.append(f"layout check requested/milestone requires compiled PDF but not found: {main_pdf.name}")
        else:
            try:
                import layout_audit
                render_dir = (paper / ".gate_cache" / "layout_preview") if args.render_pages else None
                lres = layout_audit.audit_pdf(main_pdf, venue=str(cfg.get("venue") or "arxiv"), page_limit=cfg.get("page_limit"), render_dir=render_dir)
                if isinstance(lres, list):
                    for idx, it in enumerate(lres):
                        if not isinstance(it, dict):
                            rep.errors.append(f"layout check returned malformed item #{idx}: {type(it).__name__}")
                            continue
                        kind_u, sev = str(it.get("kind") or "LAYOUT").strip(), str(it.get("severity") or "warning").lower()
                        is_inc = kind_u in ("NO_PYMUPDF", "NO_PDF") and (args.no_sorry or args.milestone)
                        msg = f"layout: {'INCOMPLETE ' if is_inc else ''}{kind_u} {str(it.get('message') or '').strip()}".strip()
                        (rep.errors if (sev == "error" or is_inc) else rep.warnings).append(msg)
                elif isinstance(lres, dict):
                    errs = list(lres.get("errors") or [])
                    rep.errors.extend(f"layout: {e}" for e in errs)
                    rep.warnings.extend(f"layout: {w}" for w in (lres.get("warnings") or []))
                    if lres.get("ok") is False and not errs:
                        rep.errors.append("layout check returned ok=false without details")
                else:
                    rep.errors.append(f"layout check returned unexpected type: {type(lres).__name__}")
            except Exception as exc:
                rep.errors.append(f"layout check failed (incomplete): {exc}")
    if args.verify_bib or (args.milestone and not args.no_verify_bib):
        bibs = [b for b in sorted(paper.rglob("*.bib")) if not (latex_text.EXCLUDED_TEX_DIRS & set(b.relative_to(paper).parts[:-1]))]
        if bibs:
            try:
                import verify_bib
                for bib_p in bibs:
                    if verify_bib.main([str(bib_p), "--offline"]) != 0:
                        rep.warnings.append(f"verify_bib reported issues in {bib_p.name}")
            except Exception as exc:
                rep.warnings.append(f"verify_bib skipped: {exc}")
    hdr_stats = f"errors {len(rep.errors)} | sorry {len(rep.sorries)} | warnings {len(rep.warnings)} | fixes {len(rep.fixes)}"
    lines = [f"# paper_gate {paper.name} {_dt.datetime.now():%Y-%m-%d %H:%M}", hdr_stats]
    for title, items in (("ERROR", rep.errors), ("SORRY", rep.sorries), ("WARN", rep.warnings), ("FIX", rep.fixes), ("INFO", rep.infos)):
        if items: lines.extend([f"\n## {title}", *(f"- {x}" for x in items)])
    out = "\n".join(lines) + "\n"
    (paper / "paper_gate_report.md").write_text(out, encoding="utf-8")
    print(out)
    return 1 if rep.errors else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Unified deterministic manuscript gate (0 LLM tokens).")
    ap.add_argument("paper_dir", nargs="?", type=Path, default=None)
    ap.add_argument("--config", type=Path, default=None)
    for flg in ("--fix", "--compile", "--milestone", "--no-compile", "--no-sorry", "--layout-check", "--render-pages", "--verify-bib", "--no-verify-bib"):
        ap.add_argument(flg, action="store_true")
    ap.add_argument("--check-bundle", type=Path, default=None)
    ap.add_argument("--polish-diff", default=None, metavar="GIT_REF")
    ap.add_argument("--rebuttal", type=Path, default=None, help="Run deterministic QA on a rebuttal Markdown/text file")
    args = ap.parse_args(argv)
    if args.rebuttal is not None:
        errs = check_rebuttal_text(args.rebuttal.read_text(encoding="utf-8-sig", errors="replace"))
        print(json.dumps({"ok": not errs, "file": str(args.rebuttal), "errors": errs}, ensure_ascii=False, indent=2))
        return 1 if errs else 0
    if args.polish_diff is not None:
        if args.paper_dir is None: ap.error("paper_dir required with --polish-diff")
        res = polish_diff.compare_git_ref(args.paper_dir, args.polish_diff)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("passed") else 1
    if args.check_bundle is not None:
        res = check_submission_archive(args.check_bundle)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1
    if args.paper_dir is None: ap.error("paper_dir is required")
    return run_gate(args.paper_dir, args)


if __name__ == "__main__":
    raise SystemExit(main())
