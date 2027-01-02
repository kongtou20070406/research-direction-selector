"""Unified CLI router & `DomainRegistrar` binder for surviving `rds.doc` verbs (`rds.doc.cli`).

Wires `doc`, `paper`, `gate`, `typeset`, `fig`, `bib`, `bilingual`, `plain`, `brief`, and `review`
into `rds.kernel.state.DEFAULT_REGISTRAR` with zero reverse kernel dependencies.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.doc.audit_claims as audit_claims
import rds.doc.audit_narrative as audit_narrative
import rds.doc.audit_plain as audit_plain
import rds.doc.audit_prefix as audit_prefix
import rds.doc.audit_prose as audit_prose
import rds.doc.bib as doc_bib
import rds.doc.bilingual as doc_bilingual
import rds.doc.cleanroom as cleanroom
import rds.doc.fig_audit as fig_audit
import rds.doc.fig_render as fig_render
import rds.doc.gate as doc_gate
import rds.doc.layout as doc_layout
import rds.doc.ledger as doc_ledger
import rds.doc.paper_basis as paper_basis
import rds.doc.pdf_visual as pdf_visual
import rds.doc.review_core as review_core
import rds.doc.review_modes as review_modes
import rds.doc.review_panel as review_panel
import rds.doc.review_prefix as review_prefix
import rds.doc.review_readers as review_readers
import rds.doc.review_rubrics as review_rubrics
import rds.doc.review_triage as review_triage
import rds.doc.tex_parse as tex_parse
import rds.kernel.fs as kfs
import rds.kernel.state as kstate
import rds.kernel.workspace as kws

_DOC_MODULES = (
    tex_parse, audit_prefix, audit_plain, audit_prose, audit_narrative, audit_claims,
    cleanroom, paper_basis, doc_gate, doc_bib, doc_bilingual, fig_audit, fig_render,
    doc_layout, doc_ledger, pdf_visual, review_core, review_modes, review_panel,
    review_prefix, review_readers, review_rubrics, review_triage,
)


def main_doc(argv: list[str] | None = None) -> int:
    """`rds doc <audit|plan|write|rewrite>` — Route-B Clean-Room Human Document Pipeline."""
    ap = argparse.ArgumentParser(prog="rds doc", description="Clean-room human document compiler & sequential readability gate.")
    sub = ap.add_subparsers(dest="subcmd")

    p_aud = sub.add_parser("audit", help="Audit `.md` / `.tex` file or directory")
    p_aud.add_argument("target", nargs="?", type=Path, default=Path("."))
    p_aud.add_argument("--genre", choices=audit_prose.VALID_GENRES, default="auto")
    p_aud.add_argument("--include-state-docs", action="store_true")
    p_aud.add_argument("--blind-cloze", action="store_true")
    p_aud.add_argument("--model", default="")
    p_aud.add_argument("--json", action="store_true")

    p_pln = sub.add_parser("plan", help="Compile or validate/toposort a TopologicalFactSheet JSON")
    p_pln.add_argument("target", nargs="?", type=Path, default=None)
    p_pln.add_argument("--genre", choices=audit_prose.VALID_GENRES, default="auto")
    p_pln.add_argument("--title", default="")
    p_pln.add_argument("--toposort", action="store_true")
    p_pln.add_argument("--out", type=Path, default=None)
    p_pln.add_argument("--json", action="store_true")

    p_wrt = sub.add_parser("write", help="Clean-room document generation from TopologicalFactSheet")
    p_wrt.add_argument("--facts", type=Path, required=True)
    p_wrt.add_argument("--out", type=Path, default=None)
    p_wrt.add_argument("--tier", choices=("auto", "worker", "frontier"), default="auto")
    p_wrt.add_argument("--model", default="")
    p_wrt.add_argument("--blind-cloze", action="store_true")
    p_wrt.add_argument("--dry-run", action="store_true")
    p_wrt.add_argument("--json", action="store_true")

    p_rew = sub.add_parser("rewrite", help="Two-pass clean-room rewrite with fact-parity lock")
    p_rew.add_argument("target", type=Path)
    p_rew.add_argument("--out", type=Path, default=None)
    p_rew.add_argument("--in-place", action="store_true")
    p_rew.add_argument("--genre", choices=audit_prose.VALID_GENRES, default="auto")
    p_rew.add_argument("--tier", choices=("auto", "worker", "frontier"), default="auto")
    p_rew.add_argument("--model", default="")
    p_rew.add_argument("--blind-cloze", action="store_true")
    p_rew.add_argument("--allow-delete", action="store_true")
    p_rew.add_argument("--dry-run", action="store_true")
    p_rew.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if not args.subcmd:
        ap.print_help(); return 0
    ws_tgt = getattr(args, "target", None) or getattr(args, "facts", None)
    proj_state = kstate.load_state(Path(kws.discover_workspace(ws_tgt)["project_root"]))
    if args.subcmd == "audit":
        res = audit_prose.audit_human_doc_path(args.target, genre=args.genre, include_state_docs=args.include_state_docs, state=proj_state, blind_cloze=args.blind_cloze, model=args.model)
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str) if args.json else audit_prose.format_audit_report(res))
        return 0 if res["ok"] else 1
    if args.subcmd == "plan":
        if args.target is not None and args.target.is_file() and args.target.suffix.lower() == ".json":
            kfs.assert_no_symlink_or_reparse(args.target)
            sheet = json.loads(args.target.read_text(encoding="utf-8-sig"))
        else:
            sheet = cleanroom.compile_fact_sheet_from_source(args.target, genre=args.genre, title=args.title)
        if args.toposort:
            sheet = cleanroom.toposort_fact_sheet(sheet)
        chk = cleanroom.validate_fact_sheet_dag(sheet)
        chk_d = chk if isinstance(chk, dict) else {"ok": not chk, "errors": chk, "unit_count": len(sheet)}
        if args.out is not None and chk_d["ok"]:
            cleanroom._atomic_write_safe(args.out, json.dumps(cleanroom.canonicalize_fact_sheet(sheet), ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"ok": chk_d["ok"], "dag": chk_d, "fact_sheet": sheet} if args.json else sheet, ensure_ascii=False, indent=2))
        return 0 if chk_d["ok"] else 1
    if args.subcmd == "write":
        kfs.assert_no_symlink_or_reparse(args.facts)
        res = cleanroom.run_cleanroom_write(json.loads(args.facts.read_text(encoding="utf-8-sig")), out_path=args.out, tier=args.tier, model=args.model, state=proj_state, blind_cloze=args.blind_cloze, dry_run=args.dry_run)
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str) if args.json else (res.get("text") or str(res.get("errors"))))
        return 0 if res["ok"] else 1
    res = cleanroom.run_cleanroom_rewrite(args.target, out_path=args.out, in_place=args.in_place, genre=args.genre, tier=args.tier, model=args.model, state=proj_state, blind_cloze=args.blind_cloze, allow_sentence_delete=args.allow_delete, dry_run=args.dry_run)
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str) if args.json else (res.get("text") or str(res.get("errors"))))
    return 0 if res["ok"] else 1


def main_paper(argv: list[str] | None = None) -> int:
    """`rds paper <curate|grant|question|stage|promote|elevate|decide|pack|status>`."""
    ap = argparse.ArgumentParser(prog="rds paper", description="Human-AI co-creation PaperBasis & candidate cockpit.")
    sub = ap.add_subparsers(dest="subcmd")
    p_cur = sub.add_parser("curate")
    p_cur.add_argument("target", nargs="?", type=Path, default=None)
    for flg in ("--thesis", "--foil", "--example", "--main", "--appendix", "--reserve"):
        p_cur.add_argument(flg, default="")
    p_cur.add_argument("--json", action="store_true")
    p_gr = sub.add_parser("grant")
    p_gr.add_argument("target", nargs="?", type=Path, default=None)
    p_gr.add_argument("--scope", required=True, choices=sorted(paper_basis.VALID_GRANT_SCOPES))
    p_gr.add_argument("--decision", required=True)
    p_gr.add_argument("--candidate", default="")
    p_q = sub.add_parser("question")
    p_q.add_argument("text"); p_q.add_argument("--target", type=Path, default=None); p_q.add_argument("--resolve", default="")
    p_st = sub.add_parser("stage"); p_st.add_argument("target", nargs="?", type=Path, default=None); p_st.add_argument("--id", default="wave1")
    p_pr = sub.add_parser("promote"); p_pr.add_argument("target", nargs="?", type=Path, default=None); p_pr.add_argument("--id", required=True)
    p_el = sub.add_parser("elevate"); p_el.add_argument("title"); p_el.add_argument("--target", type=Path, default=None)
    p_el.add_argument("--kind", default="elevate_theory", choices=("elevate_theory", "simplify_method", "fix_gap", "five_min_probe"))
    p_el.add_argument("--prop", default=""); p_el.add_argument("--details", default="")
    p_dc = sub.add_parser("decide"); p_dc.add_argument("summary"); p_dc.add_argument("--target", type=Path, default=None)
    p_dc.add_argument("--chosen", default="elevate_proof"); p_dc.add_argument("--alt", default="none")
    for flg in ("--elevation-available", "--deadline", "--unprobed", "--ab-poll", "--changes-goal-or-sampling", "--deletes-prose-or-component", "--dry-run"):
        p_dc.add_argument(flg, action="store_true")
    p_dc.add_argument("--gpu-min", type=float, default=0.0); p_dc.add_argument("--probe-min", type=float, default=0.0)
    p_dc.add_argument("--subtasks", type=int, default=1); p_dc.add_argument("--parallel-workers", type=int, default=1)
    p_dc.add_argument("--rationale", default=""); p_dc.add_argument("--falsify-line", default=""); p_dc.add_argument("--failures", type=int, default=0)
    p_pk = sub.add_parser("pack"); p_pk.add_argument("target", nargs="?", type=Path, default=None)
    p_pk.add_argument("--out", type=Path, default=None); p_pk.add_argument("--zip", dest="zip_out", type=Path, default=None)
    p_pk.add_argument("--audience", default="peer_review", choices=("peer_review", "external_agent_critique", "remote_gpu_runner", "newcomer_onboarding"))
    p_pk.add_argument("--allow", default=""); p_pk.add_argument("--json", action="store_true")
    p_stat = sub.add_parser("status"); p_stat.add_argument("target", nargs="?", type=Path, default=None); p_stat.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if not args.subcmd:
        ap.print_help(); return 0
    if args.subcmd == "curate":
        _csv = lambda s: [x.strip() for x in s.split(",") if x.strip()] if s else None
        basis = paper_basis.compile_paper_basis(args.target, thesis=args.thesis, foil=args.foil, running_example=args.example, main_ids=_csv(args.main), appendix_ids=_csv(args.appendix), reserve_ids=_csv(args.reserve))
        print(json.dumps(basis, ensure_ascii=False, indent=2) if args.json else basis["decision_card_zh"], end="")
        return 0
    if args.subcmd == "pack":
        if args.zip_out is not None:
            allow = [x.strip() for x in args.allow.split(",") if x.strip()] if args.allow else None
            print(json.dumps(paper_basis.export_cleanroom_handoff_zip(args.target, args.zip_out, audience=args.audience, allowlist=allow), ensure_ascii=False, indent=2))
            return 0
        pk = paper_basis.build_semantic_ir_pack(args.target, out_path=args.out)
        print(json.dumps(pk, ensure_ascii=False, indent=2) if args.json else pk["markdown"], end="")
        return 0
    if args.subcmd == "grant":
        print(json.dumps(paper_basis.record_human_grant(args.target, scope=args.scope, decision=args.decision, candidate_id=args.candidate), ensure_ascii=False)); return 0
    if args.subcmd == "question":
        _, pdir = paper_basis._resolve_roots(args.target)
        rec = paper_basis.resolve_user_question(pdir, "" if args.resolve == "latest" else args.resolve, args.text) if args.resolve else paper_basis.add_user_question(pdir, args.text)
        print(json.dumps(rec, ensure_ascii=False)); return 0
    if args.subcmd == "stage":
        print(json.dumps(paper_basis.stage_candidate(args.target, args.id), ensure_ascii=False)); return 0
    if args.subcmd == "promote":
        res = paper_basis.promote_candidate(args.target, args.id)
        print(json.dumps(res, ensure_ascii=False)); return 0 if res.get("ok") else 1
    if args.subcmd == "elevate":
        print(json.dumps(paper_basis.emit_solve_task(args.target, title=args.title, kind=args.kind, target_prop=args.prop, details=args.details), ensure_ascii=False)); return 0
    if args.subcmd == "decide":
        dec = paper_basis.decide_and_record(
            args.target, args.summary, record=not args.dry_run, chosen_kind=args.chosen, alternative_kind=args.alt,
            elevation_available=args.elevation_available, gpu_minutes=args.gpu_min, cpu_probe_minutes=args.probe_min,
            subtasks=args.subtasks, parallel_workers=args.parallel_workers, rationale=args.rationale, deadline_freeze=args.deadline,
            probed_yet=not args.unprobed, falsification_line=args.falsify_line, ab_poll=args.ab_poll,
            changes_goal_or_sampling=args.changes_goal_or_sampling, deletes_prose_or_component=args.deletes_prose_or_component, consecutive_failures=args.failures,
        )
        print(json.dumps(dec, ensure_ascii=False)); return 0 if dec.get("quality_ok") else 1
    root, pdir = paper_basis._resolve_roots(args.target)
    chk = paper_basis.verify_paper_basis_contract(pdir, project_root=root)
    nxt = (pdir / ".rds" / "NEXT.md").read_text(encoding="utf-8", errors="replace") if (pdir / ".rds" / "NEXT.md").is_file() else ""
    print(json.dumps({"next_md": nxt, **chk}, ensure_ascii=False) if args.json else f"{nxt or f'Paper dir: {pdir}'}\nCoverage : PASS={chk['coverage']['PASS']} FAIL={chk['coverage']['FAIL']} UNKNOWN={chk['coverage']['UNKNOWN']}")
    return 0 if chk["ok"] else 1


def main_plain(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds plain", description="Four-view plain-language, prose honesty, archive readability & ACL ARR checker.")
    ap.add_argument("file", nargs="?", type=Path, default=None)
    ap.add_argument("--mode", choices=("prose", "chat", "archive"), default="prose")
    ap.add_argument("--venue", choices=("auto", "acl", "icml", "neurips", "cvpr", "jmlr", "general"), default="auto")
    ap.add_argument("--allow-tex", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.file is not None and not args.file.exists():
        print(f"rds plain: input path not found: {args.file}", file=sys.stderr); return 2
    if args.file is not None and not args.allow_tex and ((args.file.is_file() and args.file.suffix.lower() == ".tex") or (args.file.is_dir() and any(args.file.glob("*.tex")) and not any(args.file.glob("*.md")))):
        skip = {"mode": args.mode, "skipped_tex_use_paper_gate": True, "finding_count": 0, "findings": [], "audit_risk": "low", "audit_counts": {"blocker": 0, "warn": 0, "info": 0}}
        print(json.dumps(skip, ensure_ascii=False, indent=2) if args.json else f"PLAIN_CHECK [{args.mode}] skipped .tex target (use `rds verify`, or `--allow-tex`)")
        return 0
    if args.mode == "archive":
        res = audit_prose.audit_archive_path(args.file) if args.file is not None else audit_prose.audit_archive_markdown(sys.stdin.read(), name="<stdin>")
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else audit_prose.format_archive_report(res))
        return 0 if res["ok"] else 1
    raw = audit_prose.load_text_with_inputs(args.file) if args.file else sys.stdin.read()
    res = audit_prose.check_chat(raw) if args.mode == "chat" else audit_prose.check_prose(raw, venue=args.venue)
    print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else f"PLAIN_CHECK [{res['mode']}] findings={res['finding_count']}")
    return 0


def main_typeset(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds typeset", description="Deterministic LaTeX/PDF layout audit.")
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--tex", action="append", type=Path, default=None)
    ap.add_argument("--log", type=Path, default=None); ap.add_argument("--pdf", type=Path, default=None)
    ap.add_argument("--venue", default="auto"); ap.add_argument("--page-limit", type=int, default=None)
    ap.add_argument("--overfull-pt", type=float, default=6.0)
    ap.add_argument("--render-annotated", "--render", dest="render_annotated", action="store_true")
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--snapshot-prose", "--snapshot", dest="snapshot_prose", nargs="?", const="__AUTO__", default=None)
    ap.add_argument("--verify-prose", "--verify", dest="verify_prose", nargs="?", const="__AUTO__", default=None)
    ap.add_argument("--allow-cjk", action="store_true"); ap.add_argument("--no-anonymity", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.overfull_pt < 0:
        print(f"rds typeset: --overfull-pt must be >= 0 (got {args.overfull_pt})", file=sys.stderr); return 2
    if args.page_limit is not None and args.page_limit < 1:
        print(f"rds typeset: --page-limit must be >= 1 (got {args.page_limit})", file=sys.stderr); return 2
    ws = kws.discover_workspace(args.target)
    tgt = args.target or Path(ws["paper_dir"] or ws["project_root"])
    default_snap = (tgt.parent if tgt.is_file() else tgt) / ".gate_cache" / "prose_snapshot.json"
    snap_p = (default_snap if args.snapshot_prose == "__AUTO__" else Path(args.snapshot_prose)) if args.snapshot_prose else None
    ver_p = (default_snap if args.verify_prose == "__AUTO__" else Path(args.verify_prose)) if args.verify_prose else None
    try:
        res = doc_layout.run_layout_audit(
            tgt, tex=args.tex, log=args.log, pdf=args.pdf, venue=args.venue,
            page_limit=args.page_limit, overfull_pt=args.overfull_pt,
            render_annotated=args.render_annotated, out_dir=args.out_dir,
            snapshot_prose_path=snap_p, verify_prose_path=ver_p,
            allow_cjk=args.allow_cjk, no_anonymity=args.no_anonymity,
        )
    except (FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
        print(f"rds typeset: {exc}", file=sys.stderr); return 2
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str) if args.json else doc_layout.format_layout_summary(res))
    return 0 if res.get("ok", True) else 1


def main_bib(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds bib", description="Verify & normalize BibTeX entries.")
    ap.add_argument("source", type=Path); ap.add_argument("--manuscript", type=Path, default=None)
    ap.add_argument("--cited-from", type=Path, default=None); ap.add_argument("--cache", type=Path, default=None)
    ap.add_argument("--offline", action="store_true"); ap.add_argument("--output", type=Path, default=None)
    ap.add_argument("--format-dblp", "--fix-dblp", dest="format_dblp", action="store_true")
    ap.add_argument("--out", type=Path, default=None); ap.add_argument("--no-verify", action="store_true")
    ap.add_argument("--expand-arxiv-authors", action="store_true")
    args = ap.parse_args(argv)
    res = doc_bib.run_cli(args.source, manuscript=args.manuscript, cited_from=args.cited_from, cache=args.cache, offline=args.offline, output=args.output, format_dblp=args.format_dblp, out=args.out, no_verify=args.no_verify, expand_arxiv_authors=args.expand_arxiv_authors)
    return int(res[0] if isinstance(res, tuple) else (res or 0))


def main_bilingual(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds bilingual", description="Build bilingual / Chinese easy-read PDF.")
    ap.add_argument("target", nargs="?", type=Path, default=Path("."))
    for flg in ("--en", "--bib", "--cache", "--apply-zh", "--export-pending", "--out", "--out-dir"):
        ap.add_argument(flg, type=Path, default=None)
    ap.add_argument("--prune-cache", action="store_true"); ap.add_argument("--chunk-chars", type=int, default=0)
    ap.add_argument("--title", default=""); ap.add_argument("--bilingual", action="store_true")
    ap.add_argument("--quiet-pending", action="store_true"); ap.add_argument("--no-pdf", "--no-compile", dest="compile_pdf", action="store_false")
    ap.add_argument("--emit-tex", nargs="?", const=True, default=None); ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    emit_tex_arg = Path(args.emit_tex) if isinstance(args.emit_tex, str) else args.emit_tex
    try:
        res = doc_bilingual.run_cli(args.target, en=args.en, bib=args.bib, cache=args.cache, apply_zh=args.apply_zh, export_pending=args.export_pending, prune_cache=args.prune_cache, chunk_chars=args.chunk_chars, out=args.out, out_dir=args.out_dir, title=args.title, bilingual=args.bilingual, quiet_pending=args.quiet_pending, compile_pdf=args.compile_pdf, emit_tex=emit_tex_arg)
    except (ValueError, OSError) as exc:
        print(f"rds bilingual: {exc}", file=sys.stderr); return 2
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
        prot.append(inp)
        prot.extend(sib for ext in (".py", ".tex", ".html", ".svg", ".pdf", ".json") if os.path.lexists(str(sib := inp.with_suffix(ext))))
        if ds := fig_audit._discover_source(inp): prot.append(ds)
        if dm := fig_audit._discover_manifest(inp): prot.append(dm)
    return prot


def _guard_fig_output(out_p: Path | None, protected: list[Path], *, allow_standalone_cs: bool = False) -> None:
    if out_p is None: return
    if os.path.lexists(str(out_p)) and kfs.is_reparse_or_link(out_p):
        print(f"rds fig: refusing symlink/reparse output {out_p}", file=sys.stderr); raise SystemExit(2)
    for p in protected:
        if _same_or_hardlink(out_p, p) and not (allow_standalone_cs and out_p.name.lower() == "contact_sheet.png" and p.name.lower() == "contact_sheet.png"):
            print(f"rds fig: refusing to overwrite protected input/sibling {out_p}", file=sys.stderr); raise SystemExit(2)


def main_fig(argv: list[str] | None = None) -> int:
    rest = list(argv or [])
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds fig <audit|compose|set|readability|html|tikz> [args...]"); return 0
    sub = rest[0].lower()
    if sub == "compose":
        ap = argparse.ArgumentParser(prog="rds fig compose")
        ap.add_argument("--template", type=Path, required=True); ap.add_argument("--out", type=Path, required=True)
        for flg in ("--manifest", "--charts", "--svg-dir", "--cells-out", "--html-out"): ap.add_argument(flg, type=Path, default=None)
        ap.add_argument("--panel", action="append", default=[]); ap.add_argument("--max-passes", type=int, default=3)
        ap.add_argument("--venue", default="icml"); ap.add_argument("--span", default="full")
        ap.add_argument("--png", action="store_true"); ap.add_argument("--no-render", action="store_true"); ap.add_argument("--json", action="store_true")
        args = ap.parse_args(rest[1:])
        try:
            res = fig_render.compose_and_render(args.template, args.out, manifest_path=args.manifest, panel_args=args.panel, charts=args.charts, svg_dir=args.svg_dir, cells_out=args.cells_out, max_passes=args.max_passes, html_out=args.html_out, venue=args.venue, span=args.span, png=args.png, no_render=args.no_render)
        except (FileNotFoundError, ValueError, KeyError, RuntimeError, OSError) as exc:
            print(f"rds fig compose: {exc}", file=sys.stderr); return 2
        if args.json: print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
        return 0 if res.get("ok", True) else 1
    if sub == "readability":
        ap = argparse.ArgumentParser(prog="rds fig readability"); ap.add_argument("pdf", type=Path); ap.add_argument("--max-pages", type=int, default=12); ap.add_argument("--json", action="store_true")
        args = ap.parse_args(rest[1:])
        try: res = pdf_visual.check_pdf_readability(args.pdf, max_pages=args.max_pages)
        except (FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
            print(f"rds fig readability: {exc}", file=sys.stderr); return 2
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str)); return 0 if res.get("ok", True) else 1
    if sub == "html":
        ap = argparse.ArgumentParser(prog="rds fig html"); ap.add_argument("html_file", type=Path); ap.add_argument("--out", type=Path, required=True)
        ap.add_argument("--venue", default="icml"); ap.add_argument("--span", default="full"); ap.add_argument("--png", action="store_true"); ap.add_argument("--json", action="store_true")
        args = ap.parse_args(rest[1:])
        try:
            if not args.html_file.is_file(): raise FileNotFoundError(f"HTML figure file not found: {args.html_file}")
            raw_html, eff_w = args.html_file.read_text(encoding="utf-8-sig"), fig_render.resolve_width_cm(venue=args.venue, span=args.span)
            def _html_builder(h_cm: float) -> str:
                if "{HEIGHT_CM}" in raw_html: return raw_html.replace("{HEIGHT_CM}", f"{h_cm:.2f}")
                pr = f"<style>@page {{ size: {eff_w:.2f}cm {h_cm:.2f}cm; margin: 0; }}</style>"
                return raw_html.replace("</head>", pr + "</head>") if "</head>" in raw_html else (pr + raw_html)
            res = fig_render.render_html_pdf(_html_builder, args.out, png_dpi=(300 if args.png else None))
        except (FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
            print(f"rds fig html: {exc}", file=sys.stderr); return 2
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str)); return 0 if res.get("ok", True) else 1
    if sub == "tikz":
        ap = argparse.ArgumentParser(prog="rds fig tikz"); ap.add_argument("tex", type=Path); ap.add_argument("--out", type=Path, required=True)
        ap.add_argument("--png", type=Path, default=None); ap.add_argument("--dpi", type=int, default=360)
        args = ap.parse_args(rest[1:])
        try: res = fig_render.compile_tikz(args.tex, args.out, png_out=args.png, dpi=args.dpi)
        except (FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
            print(f"rds fig tikz: {exc}", file=sys.stderr); return 2
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str)); return 0 if res.get("ok", True) else 1

    is_set_sub = sub == "set"
    ap = argparse.ArgumentParser(prog="rds fig"); ap.add_argument("targets", nargs="*", type=Path)
    for flg in ("--source", "--manifest", "--tex-root", "--json-out"): ap.add_argument(flg, type=Path, default=None)
    ap.add_argument("--kind", default="auto"); ap.add_argument("--topology-spec", default="")
    ap.add_argument("--allow-cjk", action="store_true"); ap.add_argument("--out", "--contact-sheet", dest="out", type=Path, default=None)
    ap.add_argument("--cols", type=int, default=2); ap.add_argument("--json", action="store_true")
    args = ap.parse_args(rest[1:] if sub in ("audit", "set") else rest)
    raw_targets = list(args.targets) or ([c] if (is_set_sub and (c := next((d for d in (Path("figures"), Path("figs"), Path(".")) if d.is_dir() and any(d.glob("*.png"))), None))) else [])
    if not raw_targets:
        print("rds fig: target path required", file=sys.stderr); return 2
    want_set, raw_inputs = (is_set_sub or (args.out is not None)), []
    for t in raw_targets:
        if t.is_dir():
            dir_imgs = sorted(p for p in t.iterdir() if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg"))
            non_cs = [p for p in dir_imgs if p.name.lower() != "contact_sheet.png"]
            raw_inputs.extend(p for p in dir_imgs if not (p.name.lower() == "contact_sheet.png" and not any(_same_or_hardlink(p, q) for q in non_cs)))
            if not want_set:
                stems = {p.stem.lower() for p in non_cs}
                raw_inputs.extend(pf for pf in sorted(p for p in t.iterdir() if p.is_file() and p.suffix.lower() == ".pdf") if pf.stem.lower() not in stems and pf.name.lower() != "contact_sheet.pdf")
        else:
            raw_inputs.append(t)
    if not raw_inputs:
        print(f"rds fig: no figure assets found in {', '.join(str(t) for t in raw_targets)}", file=sys.stderr); return 2
    protected = _collect_protected_fig_paths(raw_inputs, explicit_src=args.source, explicit_manifest=args.manifest)
    _guard_fig_output(args.json_out, protected)
    if want_set:
        out_png = args.out or Path("contact_sheet.png")
        _guard_fig_output(out_png, protected, allow_standalone_cs=True)
        unique_imgs: list[Path] = []
        for p in raw_inputs:
            if not any(_same_or_hardlink(p, q) for q in unique_imgs): unique_imgs.append(p)
        try: sheet_p = fig_audit.build_contact_sheet(unique_imgs, out_png, cols=args.cols)
        except (ValueError, OSError) as exc:
            print(f"rds fig set: {exc}", file=sys.stderr); raise SystemExit(2) from exc
        payload = {"status": "CREATED", "figure_count": len(unique_imgs), "contact_sheet": str(sheet_p), "audit_performed": False, "ok": True}
        if args.json_out is not None: kfs.atomic_write_json(args.json_out, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str)); return 0
    topo_stages = [s.strip() for s in args.topology_spec.split(",") if s.strip()] if args.topology_spec else None
    results = []
    for inp in raw_inputs:
        try: results.append(fig_audit.audit_figure(inp, source_path=args.source, figure_kind=args.kind, topology_stages=topo_stages, allow_cjk=args.allow_cjk, manifest_path=args.manifest, tex_root=args.tex_root))
        except (FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
            print(f"rds fig: {exc}", file=sys.stderr); raise SystemExit(2) from exc
    if args.json_out is not None: kfs.atomic_write_json(args.json_out, results)
    print(json.dumps(results if len(results) != 1 else results[0], ensure_ascii=False, indent=2, default=str))
    return 0 if all(isinstance(r, dict) and r.get("status", "PASS") != "FAIL" and r.get("ok", True) for r in results) else 1


def main_causal(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds review --mode causal", description="Physically causally-masked prefix audit.")
    ap.add_argument("target", nargs="?", type=Path, default=None); ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--waves", choices=("wave1", "wave2", "all"), default="all"); ap.add_argument("--exemplar", type=Path, default=None)
    ap.add_argument("--models", default=""); ap.add_argument("--dual-family", action="store_true")
    ap.add_argument("--min-score", type=float, default=7.0); ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    ws = kws.discover_workspace(args.target)
    pdir = Path(ws["paper_dir"]) if ws.get("paper_dir") else (args.target or Path(ws["project_root"]))
    out_dir = args.out_dir or kws.make_run_dir(pdir if pdir.is_dir() else pdir.parent, "causal")
    mlist = [m.strip() for m in args.models.split(",") if m.strip()] or None
    disp_fn = None
    if not args.dry_run:
        disp_fn = kstate.DEFAULT_REGISTRAR.get_hook("dispatch_worker")
        if not callable(disp_fn):
            import rds.kernel.cli as _kcli
            reg_fn = getattr(_kcli, "ensure_hooks_registered", None) or getattr(_kcli, "_ensure_default_hooks", None)
            if callable(reg_fn): reg_fn()
            disp_fn = kstate.DEFAULT_REGISTRAR.get_hook("dispatch_worker")
        if not callable(disp_fn): raise RuntimeError("UNAVAILABLE_HOOK:dispatch_worker")
    res = review_prefix.run_causal_masked_audit(args.target or pdir, out_dir=out_dir, waves=args.waves, exemplar=args.exemplar, models=mlist, dual_family=args.dual_family, min_score_10=args.min_score, dry_run=args.dry_run, dispatch_fn=disp_fn)
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    return 0 if (args.dry_run or res.get("ok")) else 1


def main_review(argv: list[str] | None = None) -> int:
    rest = list(argv or [])
    if "--mode" in rest:
        idx = rest.index("--mode")
        mv = rest[idx + 1] if idx + 1 < len(rest) else ""
        if mv == "causal":
            return main_causal(rest[:idx] + rest[idx + 2 :])
    return review_panel.main(rest)


def register_doc_domain(registrar: kstate.DomainRegistrar = kstate.DEFAULT_REGISTRAR) -> tuple[str, ...]:
    """Register surviving `rds.doc` CLI verbs, `audit_human_document` hook, and `doc` DomainStatus."""
    handlers = {
        "doc": main_doc, "paper": main_paper, "brief": review_readers.main_brief,
        "gate": doc_gate.main, "typeset": main_typeset, "fig": main_fig, "bib": main_bib,
        "bilingual": main_bilingual, "plain": main_plain, "review": main_review,
    }
    for verb, fn in handlers.items():
        registrar.register_cli(verb, fn)
    registrar.register_status("doc", paper_basis.build_doc_domain_status)
    if hasattr(registrar, "register_hook"):
        registrar.register_hook("audit_human_document", audit_prose.audit_human_document)
    return tuple(sorted(handlers))


def integrate_verify_doc(
    target: Path | None, root: Path, checks_run: list[str], check_statuses: dict[str, str], errors: list[str], warnings: list[str],
) -> dict[str, int]:
    """Single-call doc verification hook for `rds verify` (human docs + PaperBasis)."""
    st = kstate.load_state(root)
    audit_prose.integrate_verify_human_doc(target, checks_run, check_statuses, errors, warnings, root=root, state=st)
    return paper_basis.integrate_verify_checks(target, root, checks_run, check_statuses, errors, warnings)
