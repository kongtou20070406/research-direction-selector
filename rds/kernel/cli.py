"""Unified zero-friction research cockpit CLI (`rds`)."""

from __future__ import annotations

import argparse
import importlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.kernel.cli_ops as _cli_ops
import rds.kernel.command_sync as _command_sync
import rds.kernel.commands as _commands
import rds.kernel.doctor as _doctor
import rds.kernel.fs as _fs
import rds.kernel.profile as _profile
import rds.kernel.router as _router
import rds.kernel.routes_check as _routes_check
import rds.kernel.setup as _setup
import rds.kernel.state as _state
import rds.kernel.status as _status
import rds.kernel.sync as _sync
import rds.kernel.workspace as _ws

REPO_ROOT = Path(__file__).resolve().parents[2]
rds_workspace = _ws

USAGE = """Usage: rds <command> [args...]

Core 6 Verbs (primary daily workhorses; start here):
  status [dir] [--ai|--json]          10-second Decision Card pulse: GOAL/program/stall/paper NEXT & next step
  ask / swarm [--fast]                Worker (`rds ask`) or multi-harness swarm (`rds swarm`)
  frontier <align|check|scan|add|…>   External frontier brain (standing-on-shoulders align, scan, anti-reinvention check)
  verify [target] [flags]             One-shot deterministic audit (program, PaperBasis, manuscript, PDF, --code)
  review [target] [flags]             Blind review (`--mode pitch|outline|reader|review|freeze|closeread|advisor|causal|method-audit|theory-audit`, `--compare`)
  ops <subcmd> [args...]              Grouped infra/ops entry (`colab`, `doctor`, `sync`, `resources`, `quota`, `hub`, `sim`, …)

Core Research, Context & Publishing Workhorses:
  colab <subcmd>                      Pooled Colab GPU dispatch, watch, and fetch
  doc <plan|write|rewrite|audit>      Route-B human-readable docs & manuscript publishing
  memory <wake|trace|graph|consolidate|taste|frontier|recall|kb>  Unified memory, Structured Context Graph, & TraceKB
  handoff <pack|verify|freeze|status> Handoff v2 artifact packing & verification

v8 Domain Entrypoints (hooks / solve / state):
  hook <pre-invocation|wake>          Declarative AGY/Claude/Codex hooks
  solve <consolidate|program|formal|probe|handoff|decide>  Task consolidation, formal checks, & Handoff v2
  entity <list|promote|probe|tombstone>  Promotion-Only <=4 active slot registry & tombstones
  track <show|intent|close>           .rds/state.json intent triage & round transitions

Legacy Compatibility Aliases (collapsed; retained for existing scripts/tests):
  Paper    : paper | paper-audit | issues | pitch | brief | gate | typeset | fig | bib | behavior | bilingual | plain
             polish-start | polish-check | polish-done | cadence | revision-pdf
  Research : zero-to-one | program | formal | efficiency | probe | timeline | taste | kb | recall | pin | decide | session
  Infra    : sim | resources | quota | hub | doctor | check | sync | init | setup | env | update | probe-harnesses
"""

OPS_SUBCOMMANDS = frozenset({
    "update", "doc", "zero-to-one", "install-cli", "resources", "colab", "hub", "quota",
    "sync", "doctor", "setup", "env", "init", "check", "kb", "recall", "session", "pin",
    "decide", "sim", "handoff", "timeline", "taste", "program", "probe", "formal",
    "efficiency", "probe-harnesses", "memory", "solve", "hook", "entity", "track",
})


def _load_domain(mod_name: str) -> Any:
    """Resolve v8 `rds.*` or `extras.ops.*` module dynamically (zero static cross-package AST edges)."""
    return importlib.import_module(mod_name)


def _default_tracekb_worker_runner(
    *, root: Path, prompt_file: Path, out_file: Path, task_id: str, model: str = "stepthesis/step-5", timeout_sec: int = 240,
) -> tuple[int, str, str]:
    disp = _load_domain("rds.compute.dispatch")
    prompt = Path(prompt_file).read_text(encoding="utf-8-sig", errors="replace")
    res = disp.dispatch_worker(
        repo=Path(root), task_id=task_id, prompt=prompt, sandbox="read-only",
        model=model, out_path=Path(out_file), timeout=timeout_sec,
    )
    rc = int(res.get("returncode", 0 if res.get("ok") else 1))
    return rc, str(res.get("reply") or ""), str(res.get("error") or res.get("stderr") or "")[:240]


def _default_build_graph_wake(project_root: Path, *, max_tokens: int = 450, max_chars: int = 1_800) -> str:
    def _toks(s: str) -> int:
        cjk = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
        return cjk + (len(s) - cjk + 3) // 4
    root, cg, cl = Path(project_root).expanduser(), _load_domain("rds.memory.ctx_graph"), _load_domain("rds.memory.ctx_lenses")
    for gdir in (root / ".rds" / "context_graph", root / ".rds" / "graph"):
        try:
            np = gdir / "nodes.jsonl"
            if not np.is_file(): continue
            raw_lines = [ln for ln in np.read_text(encoding="utf-8").split("\n") if ln.strip()]
            parsed = [json.loads(ln) for ln in raw_lines]
            if not parsed or not all(isinstance(o, dict) and isinstance(o.get("id"), str) and o["id"].strip() and isinstance(o.get("logical_id"), str) and o["logical_id"].strip() for o in parsed): continue
            g = cg.ContextGraph(gdir, auto_init=False)
            st = g.stats()
            if int(st.get("node_count") or 0) <= 0 or g.get_node(parsed[0]["id"]) is None: continue
            budget = min(450, max(1, int(max_tokens)))
            hdr, ftr = f"[RDS Graph Wake · {root.name}]", "Graph CLI: rds memory graph <context|challenge|analogy|audit|search>"
            pack = cl.build_active_context(g, max_tokens=max(1, budget - _toks(hdr) - _toks(ftr) - 24))
            stat_ln = f"Graph: nodes={st.get('node_count', 0)} edges={st.get('edge_count', 0)} coverage={pack.get('coverage', 'unknown')} decision_allowed={pack.get('decision_allowed', False)}"
            body = [hdr, stat_ln] if (_toks(f"{hdr}\n{stat_ln}\n{ftr}") <= budget and len(hdr) + len(stat_ln) + len(ftr) + 2 <= max_chars) else [hdr]
            chals = list(pack.get("challenges") or [])[:2]
            extras = (["Challenges: " + " | ".join(f"{c.get('kind', '')}: {str(c.get('prompt', ''))[:80]}" for c in chals)] if chals else []) + [ln for ln in str(pack.get("rendered") or "").splitlines() if ln.strip()]
            for cand in extras:
                trial = "\n".join([*body, cand, ftr])
                if _toks(trial) <= budget and len(trial) <= max_chars: body.append(cand)
            res = "\n".join([*body, ftr])
            return res if (_toks(res) <= budget and len(res) <= max_chars) else (ftr[:max_chars] if _toks(ftr) <= budget else "")
        except Exception:
            continue
    return ""


def _default_ingest_code_diff(**code_diff: Any) -> Any:
    gdir = Path(str(code_diff.get("repo_root") or "")).expanduser() / ".rds" / "graph"
    if not (gdir / "nodes.jsonl").is_file(): return None
    tid, dsha = str(code_diff.get("task_id") or "worker"), str(code_diff.get("diff_sha256") or "")[:12]
    payload = {"kind": "code_diff", **code_diff}
    raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    return _load_domain("rds.memory.ctx_graph").ContextGraph(gdir, auto_init=False).add_node(
        logical_id=(f"code_diff:{tid}:{dsha}" if dsha else f"code_diff:{tid}"), payload=payload, raw_bytes=raw, tags=("code_diff", "rds_ask"),
    )


def ensure_hooks_registered() -> None:
    """Idempotently register all cross-layer composition-root hooks on `DEFAULT_REGISTRAR`."""
    reg = _state.DEFAULT_REGISTRAR
    hooks = (
        ("audit_human_document", lambda *a, **kw: _load_domain("rds.doc.audit_prose").audit_human_document(*a, **kw)),
        ("is_auditable_human_relpath", lambda *a, **kw: _load_domain("rds.doc.audit_prose").is_auditable_human_relpath(*a, **kw)),
        ("tracekb_worker_runner", _default_tracekb_worker_runner),
        ("dispatch_worker", lambda *a, **kw: _load_domain("rds.compute.dispatch").dispatch_worker(*a, **kw)),
        ("issue_artifact_receipt", lambda *a, **kw: _load_domain("rds.doc.paper_basis").issue_artifact_receipt(*a, **kw)),
        ("call_reviewer_json", lambda *a, **kw: _load_domain("rds.doc.review_core").call_reviewer_json(*a, **kw)),
        ("probe_proofline_capabilities", lambda *a, **kw: _load_domain("rds.compute.proofline").probe_proofline_capabilities(*a, **kw)),
        ("scan_upstream_drift", lambda *a, **kw: _load_domain("rds.solve.audit").scan_upstream_drift(*a, **kw)),
        ("ingest_code_diff", _default_ingest_code_diff),
        ("build_graph_wake", _default_build_graph_wake),
    )
    for name, fn in hooks:
        if reg.get_hook(name) is None:
            reg.register_hook(name, fn)
    if reg.get_hook("deliverable_gate") is None:
        def _gate(*a, **kw):
            kw.setdefault("doc_auditor", reg.get_hook("audit_human_document"))
            return _load_domain("rds.solve.supervisor").accept_deliverable(*a, **kw)
        reg.register_hook("deliverable_gate", _gate)


_ensure_default_hooks = ensure_hooks_registered


def _is_help(rest: list[str]) -> bool:
    return bool(rest) and any(tok in ("-h", "--help") for tok in rest)


def _run_argv_main(mod: Any, prog: str, argv: list[str]) -> int:
    old = sys.argv
    try:
        sys.argv = [prog, *argv]
        return int(mod.main() or 0)
    except SystemExit as exc:
        return int(exc.code or 0)
    finally:
        sys.argv = old


def _pop_target(rest: list[str]) -> tuple[Path | None, list[str]]:
    if rest and not rest[0].startswith("-") and Path(rest[0]).exists():
        return Path(rest[0]), rest[1:]
    return None, list(rest)


def _resolve_paper_dir(target: Path | None) -> tuple[Path, dict]:
    ws = _ws.discover_workspace(target)
    if ws["paper_dir"]:
        pdir = Path(ws["paper_dir"])
    elif target and target.is_dir():
        pdir = target.resolve()
    else:
        pdir = Path(ws["project_root"])
    return pdir, ws


def _cmd_pitch(rest: list[str]) -> int:
    if _is_help(rest):
        return int(_load_domain("rds.doc.review_panel").main(["--help"]) or 0)
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else (Path(ws["main_tex"]) if ws["main_tex"] else pdir)
    out_flags = [] if "--out-dir" in flags else ["--out-dir", str(_ws.make_run_dir(pdir, "pitch"))]
    return int(_load_domain("rds.doc.review_panel").main([str(eff), "--mode", "pitch", *out_flags, *flags]) or 0)


def _cmd_review(rest: list[str]) -> int:
    return _cli_ops.cmd_review(sys.modules[__name__], rest)


def _cmd_polish_start(rest: list[str]) -> int:
    if _is_help(rest):
        print("Usage: rds polish-start [target] [--allow-with-evidence-blockers]")
        return 0
    target, flags = _pop_target(rest)
    allow_ev = "--allow-with-evidence-blockers" in flags
    clean_flags = [f for f in flags if f != "--allow-with-evidence-blockers"]
    pdir, ws = _resolve_paper_dir(target)
    if not allow_ev and ws.get("latest_panel"):
        panel_obj = _fs.read_json_safe(Path(ws["latest_panel"]))
        tri = panel_obj.get("triage") if isinstance(panel_obj, dict) else None
        if isinstance(tri, dict) and tri.get("recommended_gate") == "return_to_experiment_loop":
            n_blk = len(tri.get("evidence_blockers") or [])
            print(f"GATE 2 BLOCK: latest review has {n_blk} open [EVIDENCE] blocker(s). Resolve experiments first or pass `--allow-with-evidence-blockers`.", file=sys.stderr)
            return 2
    eff = target if (target and target.is_file()) else pdir
    snap = str(pdir / ".gate_cache" / "polish_snapshot.json")
    try:
        _load_domain("rds.doc.audit_behavior").record_snapshot(pdir, intent="polish-start")
    except (OSError, ValueError):
        pass
    return int(_load_domain("rds.doc.cli").main_polish([str(eff), "--snapshot", snap, *clean_flags]) or 0)


def _cmd_polish_done(rest: list[str]) -> int:
    if _is_help(rest):
        print("Usage: rds polish-done [target]  (clears active .gate_cache/polish_snapshot.json)")
        return 0
    target, _ = _pop_target(rest)
    snap = _resolve_paper_dir(target)[0] / ".gate_cache" / "polish_snapshot.json"
    if snap.is_file():
        snap.unlink()
        print(f"POLISH SNAPSHOT CLEARED -> {snap}")
    else:
        print(f"No active polish snapshot under {snap.parents[1]}")
    return 0


def _cmd_polish_check(rest: list[str]) -> int:
    return _cli_ops.cmd_polish_check(sys.modules[__name__], rest)


def _cmd_gate(rest: list[str]) -> int:
    if _is_help(rest):
        return _run_argv_main(_load_domain("rds.doc.gate"), "rds gate", ["--help"])
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else pdir
    if "--polish" in flags:
        idx = flags.index("--polish")
        has_ref = (idx + 1 < len(flags)) and not flags[idx + 1].startswith("-")
        extra = flags[:idx] + flags[idx + (2 if has_ref else 1) :]
        dcli = _load_domain("rds.doc.cli")
        if has_ref:
            return int(dcli.main_polish([str(eff), "--since", flags[idx + 1], *extra]) or 0)
        if ws["polish_snapshot"]:
            return int(dcli.main_polish([str(eff), "--check-snapshot", ws["polish_snapshot"], *extra]) or 0)
        return int(dcli.main_polish([str(eff), "--since", "HEAD", *extra]) or 0)
    has_mode = any(f in flags for f in ("--milestone", "--polish-diff", "--check-bundle"))
    gate_target = eff.parent if eff.is_file() else eff
    argv = [str(gate_target), *([] if has_mode else ["--milestone"]), *flags]
    return _run_argv_main(_load_domain("rds.doc.gate"), "rds gate", argv)


def _cmd_typeset(rest: list[str]) -> int:
    if _is_help(rest):
        return int(_load_domain("rds.doc.cli").main_typeset(["--help"]) or 0)
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else (Path(ws["main_tex"]) if ws["main_tex"] else pdir)
    snap = str(pdir / ".gate_cache" / "prose_snapshot.json")
    flag_map = {"--snapshot": ["--snapshot-prose", snap], "--verify": ["--verify-prose", snap], "--render": ["--render-annotated"]}
    mapped = [item for tok in flags for item in flag_map.get(tok, [tok])]
    return int(_load_domain("rds.doc.cli").main_typeset([str(eff), *mapped]) or 0)


def _cmd_cadence(rest: list[str]) -> int:
    if _is_help(rest):
        return int(_load_domain("rds.doc.cli").main_cadence(["--help"]) or 0)
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else (Path(ws["pdf"]) if ws["pdf"] else (Path(ws["main_tex"]) if ws["main_tex"] else pdir))
    return int(_load_domain("rds.doc.cli").main_cadence([str(eff), *flags]) or 0)


def _cmd_fig(rest: list[str]) -> int:
    if rest and rest[0].lower() in ("views", "joint"):
        print(f"rds fig: `{rest[0]}` was retired; use `rds fig audit`, `rds fig set`, or `rds fig compose`.", file=sys.stderr)
        return 2
    return int(_load_domain("rds.doc.cli").main_fig(rest) or 0)


def _cmd_bib(rest: list[str]) -> int:
    dcli = _load_domain("rds.doc.cli")
    if _is_help(rest):
        return int(dcli.main_bib(["--help"]) or 0)
    target, flags = _pop_target(rest)
    bib = target if target else (Path(_resolve_paper_dir(target)[1]["bib"]) if _resolve_paper_dir(target)[1]["bib"] else None)
    if bib is None:
        print("rds bib: no .bib file found; pass path explicitly.", file=sys.stderr)
        return 2
    want_dblp = "--fix-dblp" in flags
    norm = [{"--fix-dblp": "--format-dblp"}.get(tok, tok) for tok in flags]
    if want_dblp and "--out" not in norm:
        norm.extend(["--out", str(bib.with_name(f"{bib.stem}_dblp.bib"))])
    return int(dcli.main_bib([str(bib), *norm]) or 0)


def _cmd_kb(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds kb <query> [extra tracekb/knowledge search flags]")
        return 0
    root = Path(_ws.discover_workspace()["project_root"])
    brief_p = root / ".agents" / "brief.json"
    kb_files: list[str] = []
    if brief_p.is_file():
        brief_obj = _fs.read_json_safe(brief_p)
        if isinstance(brief_obj, dict) and isinstance(brief_obj.get("knowledge"), list):
            for raw in brief_obj["knowledge"]:
                if isinstance(raw, (str, Path)) and str(raw).strip():
                    cand = Path(raw) if Path(raw).is_absolute() else (root / raw)
                    if cand.is_file():
                        kb_files.append(str(cand))
    if not kb_files:
        taste = _load_domain("rds.memory.taste")
        if hasattr(taste, "discover_kb_files"):
            kb_files = [str(p) for p in taste.discover_kb_files(project_root=root)]
    if not kb_files:
        print("rds kb: no knowledge JSONL paths configured in .agents/brief.json or profile vault", file=sys.stderr)
        return 2
    return int(_load_domain("rds.memory.tracekb").main(["search", *kb_files, "-q", rest[0], *rest[1:]]) or 0)


def _cmd_sync(rest: list[str] | None = None) -> int:
    if rest and _is_help(rest):
        print("Usage: rds sync  (auto-upgrades local profile, syncs slash commands & skills)")
        return 0
    _sync.auto_upgrade_local_profile()
    _sync.sync_commands_cli()
    if shutil.which("magpie"):
        subprocess.run(["magpie", "library", "sync"], check=False)
    else:
        _sync.sync_copies()
    return _sync.main([])


def _cmd_init(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        return _setup.main(["--help"])
    argv = rest if rest[0].startswith("-") else ["--init-project", rest[0], *rest[1:]]
    return _setup.main(argv)


def _cmd_ask(rest: list[str]) -> int:
    return _cli_ops.cmd_ask(sys.modules[__name__], rest)


def _cmd_verify(rest: list[str]) -> int:
    return _cli_ops.cmd_verify(sys.modules[__name__], rest)


def _emit_verify_compact(payload: dict, *, base_dir: Path | None = None, want_json: bool = False) -> None:
    _cli_ops.emit_verify_compact(payload, base_dir=base_dir, want_json=want_json, tempfile_mod=tempfile)


def _cmd_memory(rest: list[str]) -> int:
    """Unified memory entrypoint (`wake | trace | graph | consolidate | taste | frontier | recall | kb`)."""
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds memory <wake|trace|graph|consolidate|taste|frontier|recall|kb> [args...]")
        return 0
    sub, tail = rest[0].lower(), rest[1:]
    if sub == "wake":
        try:
            taste = _load_domain("rds.memory.taste")
            if hasattr(taste, "main_wake"):
                return int(taste.main_wake(tail) or 0)
        except Exception:
            pass
        return _router.main(["wake", *tail])
    if sub == "trace":
        tkb = _load_domain("rds.memory.tracekb")
        fn = getattr(tkb, "main_trace", tkb.main)
        return int(fn(tail) or 0)
    if sub == "graph":
        return int(_load_domain("rds.memory.ctx_cli").main(tail) or 0)
    if sub == "consolidate":
        return int(_load_domain("rds.memory.consolidate").main(tail) or 0)
    if sub == "taste":
        return int(_load_domain("rds.memory.taste").main(tail) or 0)
    if sub == "frontier":
        return int(_load_domain("rds.memory.frontier_align").main_frontier(tail) or 0)
    if sub == "recall":
        return int(_load_domain("rds.memory.telemetry").main(tail) or 0)
    if sub == "kb":
        return _cmd_kb(tail)
    print(f"rds memory: unknown subcommand {sub!r} (expected wake, trace, graph, consolidate, taste, frontier, recall, or kb)", file=sys.stderr)
    return 2


def _cmd_hook(rest: list[str]) -> int:
    """Declarative host hook dispatcher (`pre-invocation | wake | agy | claude | codex | test`)."""
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds hook <pre-invocation|wake|agy|claude|codex|test> [--client agy|claude|codex] [args...]")
        return 0
    return _router.main(rest)


def _cmd_program(rest: list[str]) -> int:
    """Full research program DAG & run FSM CLI (`rds.solve.program_ops.run_cli`)."""
    prog_mod = _load_domain("rds.solve.program")
    ops_mod = _load_domain("rds.solve.program_ops")
    try:
        return int(ops_mod.run_cli(prog_mod, rest) or 0)
    except SystemExit as exc:
        return int(exc.code or 0)


def _cmd_handoff(rest: list[str]) -> int:
    """Handoff v2 (`pack | verify | freeze | status`) + program handoff support."""
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds handoff <pack|verify|freeze|status> [args...]")
        return 0
    sub = rest[0].lower()
    if sub in ("pack", "verify", "freeze", "status"):
        return int(_load_domain("rds.solve.program_ops").main_handoff(rest) or 0)
    return _cmd_program(rest)


def _cmd_solve(rest: list[str]) -> int:
    """Unified solve entrypoint (`consolidate | program | formal | probe | handoff | decide`)."""
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds solve <consolidate|program|formal|probe|handoff|decide> [args...]")
        return 0
    sub, tail = rest[0].lower(), rest[1:]
    if sub == "consolidate":
        return int(_load_domain("rds.solve.zero_to_one").main(["consolidate", *tail]) or 0)
    if sub == "handoff":
        return _cmd_handoff(tail)
    if sub in ("program", "formal", "probe", "decide"):
        return _dispatch(sub, tail)
    print(f"rds solve: unknown subcommand {sub!r} (expected consolidate, program, formal, probe, handoff, or decide)", file=sys.stderr)
    return 2


def _cmd_entity(rest: list[str]) -> int:
    """Promotion-Only <=4 active slot registry (`list | promote | probe | tombstone`)."""
    ap = argparse.ArgumentParser(prog="rds entity", description="Promotion-Only <=4 active slot registry & tombstones.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("list", "promote", "probe", "tombstone"):
        sp = sub.add_parser(name)
        sp.add_argument("--target", type=Path, default=None)
        sp.add_argument("--json", action="store_true")
        if name == "promote":
            sp.add_argument("--tier", required=True, choices=("champion", "baseline", "challenger"))
            sp.add_argument("--machine-id", required=True)
            sp.add_argument("--human-name", required=True)
            sp.add_argument("--evidence-ref", required=True)
            sp.add_argument("--alias", action="append", default=[])
            sp.add_argument("--run-id", default="")
            sp.add_argument("--receipt", default="")
        elif name == "probe":
            sp.add_argument("--run-id", required=True)
            sp.add_argument("--diff", required=True)
            sp.add_argument("--parent-id", default=None)
            sp.add_argument("--phrase", default="")
            sp.add_argument("--metric-delta", default="")
            sp.add_argument("--receipt-ref", default="")
        elif name == "tombstone":
            sp.add_argument("--mechanism-class", required=True)
            sp.add_argument("--summary", required=True)
            sp.add_argument("--evidence", action="append", default=[])
    try:
        args = ap.parse_args(rest)
    except SystemExit as exc:
        return int(exc.code or 0)
    root = Path(_ws.discover_workspace(args.target)["project_root"])
    try:
        if args.cmd == "list":
            st = _state.load_state(root)
            res: dict[str, Any] = {
                "ok": True,
                "project_root": str(root),
                "slots": st.get("slots") or {"champion": None, "baseline": None, "challengers": []},
                "anonymous_probes": st.get("anonymous_probes") or [],
                "tombstones": st.get("tombstones") or [],
            }
        elif args.cmd == "promote":
            res = _state.promote_slot(
                root, tier=args.tier, machine_id=args.machine_id, human_name=args.human_name,
                evidence_ref=args.evidence_ref, promotion_receipt=args.receipt, aliases=args.alias, run_id=args.run_id,
            )
        elif args.cmd == "probe":
            rec = _state.register_anonymous_probe(
                root, run_id=args.run_id, parent_id=args.parent_id, config_diff=args.diff,
                human_delta_phrase=args.phrase, metric_delta=args.metric_delta, receipt_ref=args.receipt_ref,
            )
            res = {"ok": True, "probe": rec}
        else:
            rec = _state.record_mechanism_tombstone(
                root, mechanism_class=args.mechanism_class, human_summary=args.summary, evidence_refs=args.evidence,
            )
            res = {"ok": True, "tombstone": rec}
    except (ValueError, PermissionError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


def _cmd_track(rest: list[str]) -> int:
    """Inspect or transition `.rds/state.json` unified project state (`show | status | intent | close`)."""
    ap = argparse.ArgumentParser(prog="rds track", description="Unified .rds/state.json track & intent triage.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("show", "status", "intent", "close"):
        sp = sub.add_parser(name)
        sp.add_argument("--target", type=Path, default=None)
        sp.add_argument("--json", action="store_true")
        if name == "intent":
            sp.add_argument("--action", required=True, choices=("refine-main", "spawn-side-quest", "read-only-chat", "explicit-switch"))
            sp.add_argument("--title", default="")
            sp.add_argument("--objective", default="")
            sp.add_argument("--goal-ref", default="")
            sp.add_argument("--intent-ref", default="")
            sp.add_argument("--note", default="")
            sp.add_argument("--authorized", action="store_true")
        elif name == "close":
            sp.add_argument("--round-id", type=int, default=None)
    try:
        args = ap.parse_args(rest)
    except SystemExit as exc:
        return int(exc.code or 0)
    root = Path(_ws.discover_workspace(args.target)["project_root"])
    try:
        if args.cmd in ("show", "status"):
            res: dict[str, Any] = _state.load_state(root)
        elif args.cmd == "intent":
            res = _state.apply_intent(
                root, action=args.action, title=args.title, objective=args.objective,
                goal_ref=args.goal_ref, intent_ref=args.intent_ref, authorized=False, capability=None, note=args.note,
            )
        else:
            res = _state.close_round(root, round_id=args.round_id)
    except (ValueError, PermissionError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


def _cmd_swarm(rest: list[str]) -> int:
    """Multi-harness swarm CLI & MCP entrypoint (`rds.compute.swarm_iface`)."""
    mod = _load_domain("rds.compute.swarm_iface")
    if rest and rest[0].lower() == "mcp":
        return int(mod.mcp_main(rest[1:]) or 0)
    return int(mod.main(rest) or 0)


def _cmd_sim(rest: list[str]) -> int:
    """Historical replay & counterfactual simulation (`rds ops sim`) wired via DEFAULT_REGISTRAR."""
    import types

    dcli = _load_domain("rds.doc.cli")
    _state.DEFAULT_REGISTRAR.register_hook("sim_adapters", {
        "cli": sys.modules[__name__],
        "status": _status,
        "pins": _status,
        "manuscript_formal": _load_domain("rds.doc.audit_claims"),
        "paper_gate": _load_domain("rds.doc.gate"),
        "narrative": _load_domain("rds.doc.audit_narrative"),
        "plain_check": types.SimpleNamespace(main=dcli.main_plain),
        "polish_diff": _load_domain("rds.doc.audit_behavior"),
        "causal_prefix": _load_domain("rds.doc.audit_prefix"),
        "human_doc": _load_domain("rds.doc.audit_prose"),
        "paper_cockpit": _load_domain("rds.doc.paper_basis"),
        "paper_ir_pack": _load_domain("rds.doc.paper_basis"),
        "front_read": _load_domain("rds.doc.review_prefix"),
        "section_brief": _load_domain("rds.doc.review_readers"),
    })
    return int(_load_domain("rds.solve.sim").main(rest) or 0)


def _cmd_ops(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds ops <subcmd> [args...]\n  Subcommands: " + ", ".join(sorted(OPS_SUBCOMMANDS)))
        return 0
    sub, tail = rest[0].lower(), rest[1:]
    if sub == "install-cli":
        res = _setup.install_global_cli_shim()
        print(f"RDS CLI SHIM: {res['shim_path']} ({res['hint']})")
        return 0 if res.get("ok") else 1
    if sub in OPS_SUBCOMMANDS and sub in _ROUTES:
        return _dispatch(sub, tail)
    print(f"rds ops: unknown subcommand {sub!r} (expected one of: {', '.join(sorted(OPS_SUBCOMMANDS))})", file=sys.stderr)
    return 2


_ROUTES: dict[str, tuple] = {
    "status": ("kernel", _status, "main", (), None),
    "memory": ("fn", _cmd_memory),
    "hook": ("fn", _cmd_hook),
    "solve": ("fn", _cmd_solve),
    "entity": ("fn", _cmd_entity),
    "track": ("fn", _cmd_track),
    "doc": ("domain", "rds.doc.cli", "main_doc", (), None),
    "zero-to-one": ("domain", "rds.solve.zero_to_one", "main", (), None),
    "paper": ("domain", "rds.doc.cli", "main_paper", (), None),
    "frontier": ("domain", "rds.memory.frontier_align", "main_frontier", (), None),
    "ask": ("fn", _cmd_ask),
    "swarm": ("fn", _cmd_swarm),
    "verify": ("fn", _cmd_verify),
    "review": ("fn", _cmd_review),
    "ops": ("fn", _cmd_ops),
    "paper-audit": ("domain", "rds.doc.cli", "main_paper_audit", (), None),
    "issues": ("domain", "rds.doc.cli", "main_issues", (), None),
    "pitch": ("fn", _cmd_pitch),
    "brief": ("domain", "rds.doc.review_readers", "main_brief", (), None),
    "polish-start": ("fn", _cmd_polish_start),
    "polish-check": ("fn", _cmd_polish_check),
    "polish-done": ("fn", _cmd_polish_done),
    "gate": ("fn", _cmd_gate),
    "typeset": ("fn", _cmd_typeset),
    "fig": ("fn", _cmd_fig),
    "bib": ("fn", _cmd_bib),
    "behavior": ("domain", "rds.doc.cli", "main_behavior", (), None),
    "cadence": ("fn", _cmd_cadence),
    "bilingual": ("domain", "rds.doc.cli", "main_bilingual", (), None),
    "revision-pdf": ("domain", "rds.doc.cli", "main_revision_pdf", (), None),
    "plain": ("domain", "rds.doc.cli", "main_plain", (), None),
    "program": ("fn", _cmd_program),
    "formal": ("domain", "rds.solve.formal", "main", (), None),
    "efficiency": ("domain", "rds.solve.formal", "main", (), None),
    "probe": ("domain", "rds.solve.symbolic", "main_probe", (), None),
    "timeline": ("domain", "rds.memory.frontier", "main_timeline", (), None),
    "resources": ("domain", "rds.compute.fleet", "main", (), None),
    "taste": ("domain", "rds.memory.taste", "main", (), None),
    "kb": ("fn", _cmd_kb),
    "recall": ("domain", "rds.memory.telemetry", "main", (), None),
    "session": ("kernel", _state, "main_session", (), None),
    "pin": ("kernel", _status, "main_pin", (), None),
    "decide": ("domain", "rds.solve.supervisor", "main", (), None),
    "sim": ("fn", _cmd_sim),
    "handoff": ("fn", _cmd_handoff),
    "colab": ("domain", "extras.ops.colab.cli", "main", (), ["status"]),
    "quota": ("domain", "rds.compute.quota", "main", (), None),
    "hub": ("domain", "extras.ops.hub.collector", "main", (), None),
    "setup": ("kernel", _setup, "main", ("setup",), None),
    "env": ("kernel", _setup, "main", ("setup", "--report-json"), None),
    "init": ("fn", _cmd_init),
    "doctor": ("kernel", _doctor, "main", (), None),
    "check": ("kernel", _routes_check, "main", (), ["--repo-only"]),
    "probe-harnesses": ("domain", "rds.compute.harness", "main", ("probe",), None),
    "update": ("domain", "rds.kernel.update", "main", (), None),
    "sync": ("fn", _cmd_sync),
}

_KERNEL_MODULES = (
    _fs, _ws, _profile, _state, _status, _commands, _command_sync, _sync,
    _router, _routes_check, _setup, _doctor, _cli_ops,
)


def _dispatch(cmd: str, rest: list[str]) -> int:
    _ensure_default_hooks()
    spec = _ROUTES[cmd]
    kind = spec[0]
    if kind == "fn":
        return int(spec[1](rest) or 0)
    if kind == "kernel":
        _, mod, attr, prefix, default_args = spec
        eff_rest = rest or (default_args if default_args is not None else [])
        return int(getattr(mod, attr)([*prefix, *eff_rest]) or 0)
    _, mod_name, attr, prefix, default_args = spec
    eff_rest = rest or (default_args if default_args is not None else [])
    mod = _load_domain(mod_name)
    fn = getattr(mod, attr)
    return int(fn([*prefix, *eff_rest]) or 0)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(USAGE.rstrip())
        return 0
    cmd, rest = args[0].lower(), args[1:]
    if cmd in _ROUTES:
        return _dispatch(cmd, rest)
    print(f"rds: unknown command {cmd!r}\n\n{USAGE.rstrip()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
