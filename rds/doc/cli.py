"""Unified CLI router & `DomainRegistrar` binder for surviving `rds.doc` verbs (`rds.doc.cli`)."""
from __future__ import annotations
import argparse, json, os, sys
from pathlib import Path
from typing import Any
sys.dont_write_bytecode = True
from rds.doc import (
    audit_claims, bib as doc_bib, bilingual as doc_bilingual, fig_audit, fig_render,
    gate as doc_gate, hygiene as doc_hygiene, layout as doc_layout, ledger as doc_ledger,
    paper_basis, pdf_visual, review as doc_review, tex_parse,
)
from rds.kernel import fs as kfs, state as kstate, workspace as kws
_DOC_MODULES = (
    tex_parse, doc_hygiene, audit_claims, paper_basis, doc_gate, doc_bib,
    doc_bilingual, fig_audit, fig_render, doc_layout, doc_ledger, pdf_visual, doc_review,
)
def _add_flags(ap: argparse.ArgumentParser, flags: tuple[str, ...], **kw: Any) -> None:
    for flg in flags:
        ap.add_argument(flg, **kw)
def _jprint(obj: Any, *, indent: int | None = 2) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=indent, default=str))
def main_doc(argv: list[str] | None = None) -> int:
    rest = list(argv or [])
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds doc audit [target] [--genre ...] [--deep] [--model ...] [--json]")
        return 0
    return doc_hygiene.main(rest[1:] if rest[0] == "audit" else rest)
def main_plain(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds plain", description="Mechanical document leak and placeholder checker.")
    ap.add_argument("file", nargs="?", type=Path, default=None)
    ap.add_argument("--mode", choices=("prose", "chat", "archive"), default="prose")
    ap.add_argument("--deep", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.file is not None and not args.file.exists():
        print(f"rds plain: input path not found: {args.file}", file=sys.stderr)
        return 2
    res = doc_hygiene.check_plain(args.file if args.file is not None else sys.stdin.read(), mode=args.mode, deep=args.deep)
    print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else doc_hygiene.format_audit_report(res), end="\n" if args.json else "")
    return 0 if res.get("ok") else 1
def main_paper(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds paper", description="PaperBasis & candidate cockpit.")
    sub = ap.add_subparsers(dest="subcmd")
    def _t(name: str, pos: bool = True) -> argparse.ArgumentParser:
        p = sub.add_parser(name)
        p.add_argument("target", nargs="?", type=Path, default=None) if pos else p.add_argument("--target", type=Path, default=None)
        return p
    p_cur = _t("curate")
    _add_flags(p_cur, ("--thesis", "--foil", "--example", "--main", "--appendix", "--reserve"), default="")
    p_cur.add_argument("--json", action="store_true")
    p_gr = _t("grant")
    p_gr.add_argument("--scope", required=True, choices=sorted(paper_basis.VALID_GRANT_SCOPES))
    p_gr.add_argument("--decision", required=True)
    p_gr.add_argument("--candidate", default="")
    p_q = _t("question", False)
    p_q.add_argument("text")
    p_q.add_argument("--resolve", default="")
    _t("stage").add_argument("--id", default="wave1")
    _t("promote").add_argument("--id", required=True)
    p_el = _t("elevate", False)
    p_el.add_argument("title")
    p_el.add_argument("--kind", default="elevate_theory", choices=("elevate_theory", "simplify_method", "fix_gap", "five_min_probe"))
    _add_flags(p_el, ("--prop", "--details"), default="")
    p_dc = _t("decide", False)
    p_dc.add_argument("summary")
    for flg, df in (("--chosen", "elevate_proof"), ("--alt", "none"), ("--rationale", ""), ("--falsify-line", "")):
        p_dc.add_argument(flg, default=df)
    _add_flags(
        p_dc, ("--elevation-available", "--deadline", "--unprobed", "--ab-poll", "--changes-goal-or-sampling", "--deletes-prose-or-component", "--dry-run"),
        action="store_true",
    )
    _add_flags(p_dc, ("--gpu-min", "--probe-min"), type=float, default=0.0)
    for flg, df in (("--subtasks", 1), ("--parallel-workers", 1), ("--failures", 0)):
        p_dc.add_argument(flg, type=int, default=df)
    p_pk = _t("pack")
    p_pk.add_argument("--out", type=Path, default=None)
    p_pk.add_argument("--zip", dest="zip_out", type=Path, default=None)
    p_pk.add_argument("--json", action="store_true")
    _t("status").add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not args.subcmd:
        ap.print_help()
        return 0
    if args.subcmd == "curate":
        csv = lambda s: [x.strip() for x in s.split(",") if x.strip()] if s else None
        basis = paper_basis.compile_paper_basis(
            args.target, thesis=args.thesis, foil=args.foil, running_example=args.example,
            main_ids=csv(args.main), appendix_ids=csv(args.appendix), reserve_ids=csv(args.reserve),
        )
        print(json.dumps(basis, ensure_ascii=False, indent=2) if args.json else basis["decision_card_zh"], end="")
        return 0
    if args.subcmd == "pack":
        if args.zip_out is not None:
            _jprint(paper_basis.export_cleanroom_handoff_zip(args.target, args.zip_out))
            return 0
        pk = paper_basis.build_semantic_ir_pack(args.target, out_path=args.out)
        print(json.dumps(pk, ensure_ascii=False, indent=2) if args.json else pk["markdown"], end="")
        return 0
    if args.subcmd == "grant":
        _jprint(paper_basis.record_human_grant(args.target, scope=args.scope, decision=args.decision, candidate_id=args.candidate), indent=None)
        return 0
    if args.subcmd == "question":
        _, pdir = paper_basis._resolve_roots(args.target)
        rec = (
            paper_basis.resolve_user_question(pdir, "" if args.resolve == "latest" else args.resolve, args.text)
            if args.resolve else paper_basis.add_user_question(pdir, args.text)
        )
        _jprint(rec, indent=None)
        return 0
    if args.subcmd == "stage":
        _jprint(paper_basis.stage_candidate(args.target, args.id), indent=None)
        return 0
    if args.subcmd == "promote":
        res = paper_basis.promote_candidate(args.target, args.id)
        _jprint(res, indent=None)
        return 0 if res.get("ok") else 1
    if args.subcmd == "elevate":
        _jprint(paper_basis.emit_solve_task(args.target, title=args.title, kind=args.kind, target_prop=args.prop, details=args.details), indent=None)
        return 0
    if args.subcmd == "decide":
        dec = paper_basis.decide_and_record(
            args.target, args.summary, record=not args.dry_run, chosen_kind=args.chosen, alternative_kind=args.alt,
            elevation_available=args.elevation_available, gpu_minutes=args.gpu_min, cpu_probe_minutes=args.probe_min,
            subtasks=args.subtasks, parallel_workers=args.parallel_workers, rationale=args.rationale, deadline_freeze=args.deadline,
            probed_yet=not args.unprobed, falsification_line=args.falsify_line, ab_poll=args.ab_poll,
            changes_goal_or_sampling=args.changes_goal_or_sampling, deletes_prose_or_component=args.deletes_prose_or_component, consecutive_failures=args.failures,
        )
        _jprint(dec, indent=None)
        return 0 if dec.get("quality_ok") else 1
    root, pdir = paper_basis._resolve_roots(args.target)
    chk = paper_basis.verify_paper_basis_contract(pdir, project_root=root)
    nxt = (pdir / ".rds" / "NEXT.md").read_text(encoding="utf-8", errors="replace") if (pdir / ".rds" / "NEXT.md").is_file() else ""
    cov = chk["coverage"]
    summary = f"{nxt or f'Paper dir: {pdir}'}\nCoverage : PASS={cov['PASS']} FAIL={cov['FAIL']} UNKNOWN={cov['UNKNOWN']}"
    print(json.dumps({"next_md": nxt, **chk}, ensure_ascii=False) if args.json else summary)
    return 0 if chk["ok"] else 1
def main_typeset(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds typeset", description="Deterministic LaTeX/PDF layout audit.")
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--tex", action="append", type=Path, default=None)
    for flg in ("--log", "--pdf", "--out-dir"):
        ap.add_argument(flg, type=Path, default=None)
    ap.add_argument("--venue", default="auto")
    ap.add_argument("--page-limit", type=int, default=None)
    ap.add_argument("--overfull-pt", type=float, default=6.0)
    ap.add_argument("--render-annotated", "--render", dest="render_annotated", action="store_true")
    ap.add_argument("--snapshot-prose", "--snapshot", dest="snapshot_prose", nargs="?", const="__AUTO__", default=None)
    ap.add_argument("--verify-prose", "--verify", dest="verify_prose", nargs="?", const="__AUTO__", default=None)
    for flg in ("--allow-cjk", "--no-anonymity", "--json"):
        ap.add_argument(flg, action="store_true")
    args = ap.parse_args(argv)
    if args.overfull_pt < 0 or (args.page_limit is not None and args.page_limit < 1):
        print("rds typeset: invalid --overfull-pt or --page-limit", file=sys.stderr)
        return 2
    ws = kws.discover_workspace(args.target)
    tgt = args.target or Path(ws["paper_dir"] or ws["project_root"])
    default_snap = (tgt.parent if tgt.is_file() else tgt) / ".gate_cache" / "prose_snapshot.json"
    snap_p = (default_snap if args.snapshot_prose == "__AUTO__" else Path(args.snapshot_prose)) if args.snapshot_prose else None
    ver_p = (default_snap if args.verify_prose == "__AUTO__" else Path(args.verify_prose)) if args.verify_prose else None
    try:
        res = doc_layout.run_layout_audit(
            tgt, tex=args.tex, log=args.log, pdf=args.pdf, venue=args.venue, page_limit=args.page_limit,
            overfull_pt=args.overfull_pt, render_annotated=args.render_annotated, out_dir=args.out_dir,
            snapshot_prose_path=snap_p, verify_prose_path=ver_p, allow_cjk=args.allow_cjk, no_anonymity=args.no_anonymity,
        )
    except (FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
        print(f"rds typeset: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str) if args.json else doc_layout.format_layout_summary(res))
    return 0 if res.get("ok", True) else 1
def main_bib(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds bib", description="Verify & normalize BibTeX entries.")
    ap.add_argument("source", type=Path)
    for flg in ("--manuscript", "--cited-from", "--cache", "--output", "--out"):
        ap.add_argument(flg, type=Path, default=None)
    for flg in ("--offline", "--no-verify", "--expand-arxiv-authors"):
        ap.add_argument(flg, action="store_true")
    ap.add_argument("--format-dblp", "--fix-dblp", dest="format_dblp", action="store_true")
    args = ap.parse_args(argv)
    res = doc_bib.run_cli(
        args.source, manuscript=args.manuscript, cited_from=args.cited_from, cache=args.cache, offline=args.offline,
        output=args.output, format_dblp=args.format_dblp, out=args.out, no_verify=args.no_verify,
        expand_arxiv_authors=args.expand_arxiv_authors,
    )
    return int(res[0] if isinstance(res, tuple) else (res or 0))
def main_bilingual(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds bilingual", description="Build bilingual / Chinese easy-read PDF.")
    ap.add_argument("target", nargs="?", type=Path, default=Path("."))
    for flg in ("--en", "--bib", "--cache", "--apply-zh", "--export-pending", "--out", "--out-dir"):
        ap.add_argument(flg, type=Path, default=None)
    for flg in ("--prune-cache", "--bilingual", "--quiet-pending", "--json"):
        ap.add_argument(flg, action="store_true")
    ap.add_argument("--chunk-chars", type=int, default=0)
    ap.add_argument("--title", default="")
    ap.add_argument("--no-pdf", "--no-compile", dest="compile_pdf", action="store_false")
    ap.add_argument("--emit-tex", nargs="?", const=True, default=None)
    args = ap.parse_args(argv)
    try:
        emit_t = Path(args.emit_tex) if isinstance(args.emit_tex, str) else args.emit_tex
        res = doc_bilingual.run_cli(
            args.target, en=args.en, bib=args.bib, cache=args.cache, apply_zh=args.apply_zh,
            export_pending=args.export_pending, prune_cache=args.prune_cache, chunk_chars=args.chunk_chars,
            out=args.out, out_dir=args.out_dir, title=args.title, bilingual=args.bilingual,
            quiet_pending=args.quiet_pending, compile_pdf=args.compile_pdf, emit_tex=emit_t,
        )
    except (ValueError, OSError) as exc:
        print(f"rds bilingual: {exc}", file=sys.stderr)
        return 2
    rc, payload = res if isinstance(res, tuple) else (int(res or 0), {"ok": not res})
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return int(rc)
def _same_or_hardlink(a: Path, b: Path) -> bool:
    try:
        return a.expanduser().resolve() == b.expanduser().resolve() or (os.path.lexists(str(a)) and os.path.lexists(str(b)) and os.path.samefile(a, b))
    except OSError:
        return False
def _collect_protected_fig_paths(inputs: list[Path], explicit_src: Path | None = None, explicit_manifest: Path | None = None) -> list[Path]:
    prot = [p for p in (explicit_src, explicit_manifest) if p is not None]
    for inp in inputs:
        prot.extend([inp, *(sib for ext in (".py", ".tex", ".html", ".svg", ".pdf", ".json") if os.path.lexists(str(sib := inp.with_suffix(ext))))])
        for discovered in (fig_audit._discover_source(inp), fig_audit._discover_manifest(inp)):
            if discovered:
                prot.append(discovered)
    return prot
def _guard_fig_output(out_p: Path | None, protected: list[Path], *, allow_standalone_cs: bool = False) -> None:
    if out_p is None:
        return
    if os.path.lexists(str(out_p)) and kfs.is_reparse_or_link(out_p):
        print(f"rds fig: refusing symlink/reparse output {out_p}", file=sys.stderr)
        raise SystemExit(2)
    for p in protected:
        if _same_or_hardlink(out_p, p) and not (allow_standalone_cs and out_p.name.lower() == "contact_sheet.png" and p.name.lower() == "contact_sheet.png"):
            print(f"rds fig: refusing to overwrite protected input/sibling {out_p}", file=sys.stderr)
            raise SystemExit(2)
def main_fig(argv: list[str] | None = None) -> int:
    rest = list(argv or [])
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds fig <audit|compose|set|readability|html|tikz> [args...]")
        return 0
    sub = rest[0].lower()
    if sub == "compose":
        ap = argparse.ArgumentParser(prog="rds fig compose")
        _add_flags(ap, ("--template", "--out"), type=Path, required=True)
        _add_flags(ap, ("--manifest", "--charts", "--svg-dir", "--cells-out", "--html-out"), type=Path, default=None)
        ap.add_argument("--panel", action="append", default=[])
        ap.add_argument("--max-passes", type=int, default=3)
        for flg, df in (("--venue", "icml"), ("--span", "full")):
            ap.add_argument(flg, default=df)
        _add_flags(ap, ("--png", "--no-render", "--json"), action="store_true")
        args = ap.parse_args(rest[1:])
        try:
            res = fig_render.compose_and_render(
                args.template, args.out, manifest_path=args.manifest, panel_args=args.panel, charts=args.charts,
                svg_dir=args.svg_dir, cells_out=args.cells_out, max_passes=args.max_passes, html_out=args.html_out,
                venue=args.venue, span=args.span, png=args.png, no_render=args.no_render,
            )
        except (FileNotFoundError, ValueError, KeyError, RuntimeError, OSError) as exc:
            print(f"rds fig compose: {exc}", file=sys.stderr)
            return 2
        if args.json:
            _jprint(res)
        return 0 if res.get("ok", True) else 1
    if sub in ("readability", "html", "tikz"):
        ap = argparse.ArgumentParser(prog=f"rds fig {sub}")
        ap.add_argument("src", type=Path)
        if sub == "readability":
            ap.add_argument("--max-pages", type=int, default=12)
            ap.add_argument("--json", action="store_true")
        else:
            ap.add_argument("--out", type=Path, required=True)
            if sub == "html":
                for flg, df in (("--venue", "icml"), ("--span", "full")):
                    ap.add_argument(flg, default=df)
                _add_flags(ap, ("--png", "--json"), action="store_true")
            else:
                ap.add_argument("--png", type=Path, default=None)
                ap.add_argument("--dpi", type=int, default=360)
        args = ap.parse_args(rest[1:])
        try:
            if sub == "readability":
                res = pdf_visual.check_pdf_readability(args.src, max_pages=args.max_pages)
            elif sub == "tikz":
                res = fig_render.compile_tikz(args.src, args.out, png_out=args.png, dpi=args.dpi)
            else:
                if not args.src.is_file():
                    raise FileNotFoundError(f"HTML figure file not found: {args.src}")
                raw_html, eff_w = args.src.read_text(encoding="utf-8-sig"), fig_render.resolve_width_cm(venue=args.venue, span=args.span)
                def _builder(h_cm: float) -> str:
                    if "{HEIGHT_CM}" in raw_html:
                        return raw_html.replace("{HEIGHT_CM}", f"{h_cm:.2f}")
                    pr = f"<style>@page {{ size: {eff_w:.2f}cm {h_cm:.2f}cm; margin: 0; }}</style>"
                    return raw_html.replace("</head>", pr + "</head>") if "</head>" in raw_html else (pr + raw_html)
                res = fig_render.render_html_pdf(_builder, args.out, png_dpi=(300 if args.png else None))
        except (FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
            print(f"rds fig {sub}: {exc}", file=sys.stderr)
            return 2
        _jprint(res)
        return 0 if res.get("ok", True) else 1
    is_set_sub = sub == "set"
    ap = argparse.ArgumentParser(prog="rds fig")
    ap.add_argument("targets", nargs="*", type=Path)
    _add_flags(ap, ("--source", "--manifest", "--tex-root", "--json-out"), type=Path, default=None)
    ap.add_argument("--kind", default="auto")
    ap.add_argument("--topology-spec", default="")
    _add_flags(ap, ("--allow-cjk", "--json"), action="store_true")
    ap.add_argument("--out", "--contact-sheet", dest="out", type=Path, default=None)
    ap.add_argument("--cols", type=int, default=2)
    args = ap.parse_args(rest[1:] if sub in ("audit", "set") else rest)
    auto_dir = next((d for d in (Path("figures"), Path("figs"), Path(".")) if d.is_dir() and any(d.glob("*.png"))), None)
    raw_targets = list(args.targets) or ([auto_dir] if (is_set_sub and auto_dir) else [])
    if not raw_targets:
        print("rds fig: target path required", file=sys.stderr)
        return 2
    want_set, raw_inputs = (is_set_sub or (args.out is not None)), []
    for t in raw_targets:
        if t.is_dir():
            dir_imgs = sorted(p for p in t.iterdir() if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg"))
            non_cs = [p for p in dir_imgs if p.name.lower() != "contact_sheet.png"]
            raw_inputs.extend(p for p in dir_imgs if not (p.name.lower() == "contact_sheet.png" and not any(_same_or_hardlink(p, q) for q in non_cs)))
            if not want_set:
                stems = {p.stem.lower() for p in non_cs}
                raw_inputs.extend(
                    pf for pf in sorted(t.iterdir())
                    if pf.is_file() and pf.suffix.lower() == ".pdf" and pf.stem.lower() not in stems and pf.name.lower() != "contact_sheet.pdf"
                )
        else:
            raw_inputs.append(t)
    if not raw_inputs:
        print(f"rds fig: no figure assets found in {', '.join(str(t) for t in raw_targets)}", file=sys.stderr)
        return 2
    protected = _collect_protected_fig_paths(raw_inputs, explicit_src=args.source, explicit_manifest=args.manifest)
    _guard_fig_output(args.json_out, protected)
    if want_set:
        _guard_fig_output(out_png := (args.out or Path("contact_sheet.png")), protected, allow_standalone_cs=True)
        unique_imgs: list[Path] = []
        for p in raw_inputs:
            if not any(_same_or_hardlink(p, q) for q in unique_imgs):
                unique_imgs.append(p)
        try:
            sheet_p = fig_audit.build_contact_sheet(unique_imgs, out_png, cols=args.cols)
        except (ValueError, OSError) as exc:
            print(f"rds fig set: {exc}", file=sys.stderr)
            raise SystemExit(2) from exc
        payload = {"status": "CREATED", "figure_count": len(unique_imgs), "contact_sheet": str(sheet_p), "audit_performed": False, "ok": True}
        if args.json_out is not None:
            kfs.atomic_write_json(args.json_out, payload)
        _jprint(payload)
        return 0
    topo_stages = [s.strip() for s in args.topology_spec.split(",") if s.strip()] if args.topology_spec else None
    results = []
    for inp in raw_inputs:
        try:
            results.append(fig_audit.audit_figure(
                inp, source_path=args.source, figure_kind=args.kind, topology_stages=topo_stages,
                allow_cjk=args.allow_cjk, manifest_path=args.manifest, tex_root=args.tex_root,
            ))
        except (FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
            print(f"rds fig: {exc}", file=sys.stderr)
            raise SystemExit(2) from exc
    if args.json_out is not None:
        kfs.atomic_write_json(args.json_out, results)
    _jprint(results if len(results) != 1 else results[0])
    return 0 if all(isinstance(r, dict) and r.get("status", "PASS") != "FAIL" and r.get("ok", True) for r in results) else 1
def main_review(argv: list[str] | None = None) -> int:
    return doc_review.main(argv)
def register_doc_domain(registrar: kstate.DomainRegistrar = kstate.DEFAULT_REGISTRAR) -> tuple[str, ...]:
    handlers = {
        "doc": main_doc, "paper": main_paper, "gate": doc_gate.main, "typeset": main_typeset,
        "fig": main_fig, "bib": main_bib, "bilingual": main_bilingual, "plain": main_plain, "review": main_review,
    }
    for verb, fn in handlers.items():
        registrar.register_cli(verb, fn)
    registrar.register_status("doc", paper_basis.build_doc_domain_status)
    if hasattr(registrar, "register_hook"):
        registrar.register_hook("audit_human_document", doc_hygiene.audit_human_document)
        registrar.register_hook("is_auditable_human_relpath", doc_hygiene.is_auditable_human_relpath)
        registrar.register_hook("call_reviewer_json", doc_review.call_reviewer_json)
    return tuple(sorted(handlers))
def integrate_verify_doc(target: Path | None, root: Path, checks_run: list[str], check_statuses: dict[str, str], errors: list[str], warnings: list[str]) -> dict[str, int]:
    st = kstate.load_state(root)
    scan_root = target if (target is not None and target.is_dir()) else root
    h_errs, h_warns, audited = doc_hygiene.integrate_verify_human_doc(scan_root, state=st)
    if audited:
        checks_run.append("doc_hygiene")
        check_statuses["doc_hygiene"] = "FAIL" if h_errs else "PASS"
        errors.extend(f"hygiene: {e}" for e in h_errs)
        warnings.extend(f"hygiene: {w}" for w in h_warns)
    return paper_basis.integrate_verify_checks(target, root, checks_run, check_statuses, errors, warnings)
