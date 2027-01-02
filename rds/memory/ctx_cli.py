"""CLI entrypoint for `rds memory graph` (`init|record|apply|run|pack|commit|merge|since|checkpoint|audit|...`)."""

from __future__ import annotations

import argparse, hashlib, json, math, os, sqlite3, subprocess, sys, time
from collections import Counter
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from rds.kernel import profile as _profile, workspace as _ws
from rds.memory import (
    ctx_adapters as _ca, ctx_analogy as _can, ctx_bus as _cbus, ctx_graph as _cg,
    ctx_ingest as _ci, ctx_labels as _clb, ctx_lenses as _cl, ctx_line as _cline, ctx_stats as _cs,
)

_EXPORT_FORMATS = {
    "prov-json": _ca.export_prov_json,
    "ro-crate": _ca.export_ro_crate,
    "lean": _ca.export_lean_obligations,
    "causal-stub": _ca.export_causal_stub,
}
_RECORD_KINDS = ("claim", "dead_end", "decision", "assumption", "pivot", "open_gap", "heuristic", "hard_core")
_RECORD_STATUSES = ("verified", "refuted", "open", "unverified")
_DEFAULT_RECORD_STATUS = {"dead_end": "refuted", "assumption": "unverified", "open_gap": "unverified"}
_BUS_READONLY_CMDS = frozenset({"since", "since-commit", "checkpoint-load"})
_BUS_WRITE_CMDS = frozenset({"commit", "merge", "checkpoint-save", "checkpoint"})
_BUS_CMDS = _BUS_READONLY_CMDS | _BUS_WRITE_CMDS
_READONLY_CMDS = frozenset({"stats", "blast", "context", "pack", "audit", "challenge", "programme", "search", "verify", "export", "analogy"}) | _BUS_READONLY_CMDS


def _safe_resolve(raw: Path | str) -> Path | None:
    try: return Path(raw).expanduser().resolve()
    except OSError: return None


def _has_graph_files(p: Path | None) -> bool:
    if p is None: return False
    try: return p.is_dir() and any((p / f).is_file() for f in ("nodes.jsonl", "graph.sqlite"))
    except OSError: return False


def _default_graph_dir(*, readonly: bool = False) -> Path | None:
    env_dir = os.environ.get("RDS_CONTEXT_GRAPH", "").strip()
    if env_dir:
        cand = _safe_resolve(env_dir)
        return cand if (cand is not None and (not readonly or _has_graph_files(cand))) else None
    try:
        proj = _safe_resolve(_ws.discover_workspace()["project_root"])
    except OSError:
        proj = None
    if proj is not None:
        for local_cand in (proj / ".rds" / "context_graph", proj / ".rds" / "graph"):
            if _has_graph_files(local_cand):
                return local_cand
    if not readonly:
        return (proj / ".rds" / "context_graph") if proj is not None else None
    global_cands: list[Path] = []
    if (tg := os.environ.get("RDS_TRACEKB_GRAPH", "").strip()) and (rp := _safe_resolve(tg)) is not None:
        global_cands.append(rp)
    if (tr := os.environ.get("RDS_TRACEKB_ROOT", "").strip()) and (rp := _safe_resolve(tr)) is not None:
        global_cands.append(rp / "graph")
    if (pr := _profile_tracekb_root()) and (rp := _safe_resolve(pr)) is not None:
        global_cands.append(rp / "graph")
    for gc in global_cands:
        if _has_graph_files(gc):
            return gc
    return None


def _profile_tracekb_root() -> str | None:
    try:
        prof = _profile.load_profile()
        if isinstance(prof, dict) and str(prof.get("tracekb_root") or "").strip():
            return str(prof["tracekb_root"]).strip()
    except Exception:
        pass
    return None


def _parse_json_or_str(raw: str | None) -> Any:
    if raw is None or not (txt := str(raw).strip()): return None
    try: return json.loads(txt)
    except ValueError: return txt


def _parse_json_dict(raw: str | None, *, flag: str) -> dict[str, Any] | None:
    if raw is None or not str(raw).strip(): return None
    obj = json.loads(raw)
    if not isinstance(obj, dict): raise ValueError(f"{flag} must decode to a JSON object")
    return obj


def _json_safe(obj: Any) -> Any:
    if hasattr(obj, "to_dict") and callable(obj.to_dict): return _json_safe(obj.to_dict())
    if isinstance(obj, dict): return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)): return [_json_safe(v) for v in obj]
    return str(obj) if isinstance(obj, Path) else obj


def _emit(payload: dict[str, Any], *, err: bool = False, text_cmd: str = "") -> None:
    stream = sys.stderr if err else sys.stdout
    if text_cmd and not err:
        print(_clb.format_lens_text(text_cmd, _json_safe(payload)), file=stream)
        return
    print(json.dumps(_json_safe(payload), ensure_ascii=False, indent=2, sort_keys=False), file=stream)


class _JsonArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that emits structured JSON errors to stderr on CLI usage failures."""

    def error(self, message: str) -> None:
        _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": message}, err=True)
        raise SystemExit(2)


def _resolve_existing_node_id(graph: _cg.ContextGraph, ref: str, snapshot: str | None = None) -> str | None:
    """Resolve an exact node SHA-256 ID, logical_id, or unique >=8-char hex prefix (optional leading `@`)."""
    cleaned = str(ref or "").strip().lstrip("@")
    if not cleaned:
        return None
    if graph.get_node(cleaned, snapshot=snapshot) is not None:
        return cleaned
    if by_lid := graph.get_nodes_by_logical_id(cleaned, snapshot=snapshot):
        return by_lid[-1].id
    if len(cleaned) >= 8 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
        n_cut = graph.snapshot_cut(snapshot)[0]
        cut_sql, tail = (" AND seq <= ?", (n_cut,)) if n_cut is not None else ("", ())
        with graph._conn_ctx() as conn:  # noqa: SLF001
            rows = conn.execute(f"SELECT id FROM nodes WHERE id LIKE ?{cut_sql} LIMIT 2", (cleaned.lower() + "%", *tail)).fetchall()
        if len(rows) == 1:
            return str(rows[0][0])
    return None


def _resolve_node_ref(graph: _cg.ContextGraph, ref: str, snapshot: str | None = None) -> str:
    """Resolve either an exact node SHA-256 ID, unique hex prefix, or logical_id to a node ID."""
    found = _resolve_existing_node_id(graph, ref, snapshot=snapshot)
    return found if found is not None else ref


def _extract_leading_graph(argv: list[str]) -> tuple[str | None, list[str]]:
    """Allow `--graph DIR` / `-g DIR` before the subcommand as well as after it."""
    graph_opt: str | None = None
    out: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if not out and tok in ("--graph", "-g") and i + 1 < len(argv):
            graph_opt = argv[i + 1]
            i += 2
            continue
        if not out and tok.startswith("--graph="):
            graph_opt = tok.split("=", 1)[1]
            i += 1
            continue
        out.append(tok)
        i += 1
    return graph_opt, out


def _add_common_flags(sp: argparse.ArgumentParser, *, with_snapshot: bool = True, with_text: bool | None = None) -> None:
    sp.add_argument("--graph", "-g", default=None, help="Context graph directory (default: local .rds/context_graph, or global TraceKB for read-only lenses)")
    if with_snapshot:
        sp.add_argument("--snapshot", default=None, help="Pinned snapshot ID")
    sp.add_argument("--json", action="store_true", help="Emit JSON output (default)")
    if with_snapshot if with_text is None else with_text:
        sp.add_argument("--text", action="store_true", help="Emit human-readable text summary")


def _build_parser() -> argparse.ArgumentParser:
    ap = _JsonArgumentParser(
        prog="rds memory graph",
        description="Structured Scientific Context flat graph & stateless derived lenses.",
    )
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=_JsonArgumentParser)

    sp_init = sub.add_parser("init", help="Initialize a flat immutable context graph directory.")
    _add_common_flags(sp_init, with_snapshot=False)

    sp_rec = sub.add_parser("record", help="Record a structured claim/dead_end/decision/assumption/pivot/open_gap/heuristic/hard_core.")
    _add_common_flags(sp_rec, with_snapshot=False)
    for fl, kw in (
        ("--kind", {"required": True, "choices": _RECORD_KINDS}), ("--text", {"required": True}),
        ("--status", {"default": None, "choices": _RECORD_STATUSES}), ("--assumption", {"action": "append", "default": []}),
        ("--project", {"default": ""}), ("--evidence", {"action": "append", "default": []}),
        ("--refutes", {"action": "append", "default": []}), ("--depends-on", {"dest": "depends_on", "action": "append", "default": []}),
        ("--programme", {"default": None}), ("--source-url", {"default": None}),
        ("--strict-edges", {"action": "store_true"}), ("--root-observation", {"action": "store_true"}),
        ("--mirror-global", {"action": "store_true"}),
    ):
        sp_rec.add_argument(fl, **kw)

    sp_node = sub.add_parser("add-node", help="Append an immutable content-addressed node.")
    _add_common_flags(sp_node, with_snapshot=False)
    for fl, kw in (
        ("--logical-id", {"default": ""}), ("--valid-time", {"default": ""}), ("--media-type", {"default": "application/json"}),
        ("--payload", {"default": None}), ("--payload-file", {"type": Path, "default": None}), ("--text", {"default": None}),
        ("--file", {"dest": "raw_file", "type": Path, "default": None}), ("--tag", {"action": "append", "default": []}),
        ("--attrs", {"default": None}),
    ):
        sp_node.add_argument(fl, **kw)
    sp_node.add_argument("--span", nargs=2, type=int, metavar=("START", "END"), default=None)

    sp_edge = sub.add_parser("add-edge", help="Append an immutable directed edge.")
    _add_common_flags(sp_edge, with_snapshot=False)
    for fl, kw in (
        ("--src", {"required": True}), ("--dst", {"required": True}), ("--kind", {"required": True, "choices": sorted(_cg.VALID_EDGE_KINDS)}),
        ("--role", {"default": ""}), ("--scope", {"default": None}), ("--revision", {"default": "1"}), ("--qualifiers", {"default": None}),
    ):
        sp_edge.add_argument(fl, **kw)

    sp_imp = sub.add_parser("import-tracekb", help="Losslessly import a TraceKB directory into the graph.")
    _add_common_flags(sp_imp, with_snapshot=False)
    sp_imp.add_argument("source", nargs="?", default=None, help="TraceKB root directory")
    sp_imp.add_argument("--source", dest="source_opt", default=None, help="TraceKB root directory (flag form)")

    sp_link = sub.add_parser("capture-link", help="Capture external hyperlink under zero-trust EXTERNAL_CLAIM.")
    _add_common_flags(sp_link, with_snapshot=False)
    for fl, kw in (
        ("--uri", {"required": True}), ("--retrieved-at", {"default": None}), ("--link-kind", {"default": "external_web"}),
        ("--etag", {"default": ""}), ("--commit-sha", {"default": ""}), ("--version", {"default": ""}),
        ("--text", {"default": None}), ("--title", {"default": ""}),
        ("--derived-from", {"action": "append", "default": []}), ("--tag", {"action": "append", "default": []}),
    ):
        sp_link.add_argument(fl, **kw)
    sp_link.add_argument("--file", dest="raw_file", type=Path, default=None)
    sp_link.add_argument("--span", nargs=2, type=int, metavar=("START", "END"), default=None)

    sp_run = sub.add_parser("ingest-run", help="Deterministically ingest a run_meta/RESULTS/Lean artifact.")
    _add_common_flags(sp_run, with_snapshot=False)
    for fl, kw in (
        ("--repo-root", {"type": Path, "default": None}), ("--run-meta", {"type": Path, "default": None}),
        ("--results", {"type": Path, "default": None}), ("--mode", {"default": "exploratory"}),
        ("--data-ref", {"action": "append", "default": []}), ("--commit-sha", {"default": ""}),
        ("--lean-receipt", {"default": None}), ("--logical-prefix", {"default": ""}),
    ):
        sp_run.add_argument(fl, **kw)

    sp_scan = sub.add_parser("scan-project", help="Idempotently scan a project root for first-hand docs (opt-in --include-fingerprints for runs/lean/git).")
    _add_common_flags(sp_scan, with_snapshot=False)
    sp_scan.add_argument("project_root", nargs="?", default=None, help="Project root directory")
    sp_scan.add_argument("--project-root", dest="project_root_opt", default=None, help="Project root (flag form)")
    sp_scan.add_argument("--max-commits", type=int, default=25, help="Max git commits to scan (requires --include-fingerprints)")
    sp_scan.add_argument("--include-fingerprints", action="store_true", help="Also sweep bulk run_artifact / .lean / git_commit fingerprint stubs")

    sp_ob = sub.add_parser("ingest-obelisk", help="Ingest structured Obelisk sessions JSON/JSONL with shared assumptions.")
    _add_common_flags(sp_ob, with_snapshot=False)
    sp_ob.add_argument("source", nargs="?", default=None, help="Path to sessions JSON or JSONL file")
    sp_ob.add_argument("--file", dest="source_file", type=Path, default=None, help="Path to sessions JSON/JSONL file")
    sp_ob.add_argument("--sessions-json", default=None, help="Inline JSON list/object of session records")

    sp_ch = sub.add_parser("challenge", help="Run 5 deterministic topological skepticism triggers.")
    _add_common_flags(sp_ch)

    sp_pr = sub.add_parser("programme", help="Evaluate Lakatos research programme health.")
    _add_common_flags(sp_pr)
    sp_pr.add_argument("programme", nargs="?", default=None, help="Programme node ID or logical_id")
    sp_pr.add_argument("--node", "--programme", dest="programme_opt", default=None, help="Programme node ID (flag form)")

    sp_an = sub.add_parser("analogy", help="Cross-domain structural analogy retrieval with Duhem-Quine assumption diffs.")
    _add_common_flags(sp_an)
    sp_an.add_argument("query", help="Obstruction or problem description (EN/ZH)")
    sp_an.add_argument("--exclude-project", default="", help="Exclude nodes from this project to force cross-domain transfer")
    sp_an.add_argument("--assumption", action="append", default=[], help="Repeatable assumption verified/present in current context")
    sp_an.add_argument("--limit", type=int, default=3, help="Max cross-domain analogies to return")

    sp_mc = sub.add_parser("ingest-math-catalog", help="Idempotently ingest a JSON math-tool/lemma catalog.")
    _add_common_flags(sp_mc, with_snapshot=False)
    sp_mc.add_argument("catalog", help="Path to JSON math-tool catalog")
    sp_mc.add_argument("--tag", default="math_tool", help="Catalog tag (default: math_tool)")

    sp_stats = sub.add_parser("stats", help="Graph summary or fail-closed statistical lens on an assessment.")
    _add_common_flags(sp_stats)
    sp_stats.add_argument("--assessment", default=None, help="Assessment node ID or logical_id")
    sp_stats.add_argument("--alpha", type=float, default=None, help="Optional significance level override")
    sp_stats.add_argument("--test-index", type=int, default=None, help="Optional persistent alpha-spending index")

    sp_blast = sub.add_parser("blast", help="Compute 5-state Blast Radius from a tainted/revised node.")
    _add_common_flags(sp_blast)
    sp_blast.add_argument("node", nargs="?", default=None, help="Tainted/revised node ID or logical_id")
    sp_blast.add_argument("--node", dest="node_opt", default=None, help="Tainted/revised node ID (flag form)")
    sp_blast.add_argument("--scope", default=None, help="Optional JSON or string scope")
    sp_blast.add_argument("--revision", default=None, help="Optional JSON object revision payload")

    sp_ctx = sub.add_parser("context", help="Build <1k-token active context pack & priority queue.")
    _add_common_flags(sp_ctx)
    sp_ctx.add_argument("--goal", default="", help="Optional goal logical_id or node ID")
    sp_ctx.add_argument("--max-tokens", type=int, default=1000, help="Hard token budget (fail-closed on overflow)")

    sp_pack = sub.add_parser("pack", help="Compile 0-LLM task-scoped `rds.ctx_line.v1` working-context pack.")
    _add_common_flags(sp_pack)
    sp_pack.add_argument("--task", default="", help="Optional task query for 2-hop indexed subgraph selection")
    sp_pack.add_argument("--budget", type=int, default=450, help="Hard token budget (default: 450)")
    sp_pack.add_argument("--client", default="plain", choices=("plain", "agy", "claude", "codex", "pi"), help="Target harness wrapper")

    sp_app = sub.add_parser("apply", help="Atomically apply `rds.ctx_line.v1` text from stdin (-), file, or inline string.")
    _add_common_flags(sp_app, with_snapshot=False)
    sp_app.add_argument("source", nargs="?", default="-", help="Inline ctx_line text, file path, or '-' for stdin")
    sp_app.add_argument("--project", default="", help="Project name (default: active workspace name)")
    sp_app.add_argument("--mirror-global", action="store_true", help="Also mirror into global TraceKB graph")

    sp_grun = sub.add_parser("run", help="Run a command or ingest a JSON receipt, wire explicit verdict & update TMS.")
    _add_common_flags(sp_grun, with_snapshot=False)
    for fl, kw in (
        ("--claim", {"default": ""}), ("--depends", {"action": "append", "default": []}), ("--spec", {"default": ""}),
        ("--project", {"default": ""}), ("--receipt", {"type": Path, "default": None}),
        ("--verdict", {"default": "", "choices": ("", "pass", "support", "fail", "reject", "refute", "inconclusive")}),
        ("--timeout", {"type": int, "default": 300}), ("--split-hash", {"default": ""}), ("--budget", {"default": ""}),
        ("--require-parent", {"action": "store_true"}),
    ):
        sp_grun.add_argument(fl, **kw)
    sp_grun.add_argument("--cmd", dest="run_cmd", default="")
    sp_grun.add_argument("--argv", nargs=argparse.REMAINDER, default=None)

    _cp_common = (
        ("--pinned", {"action": "append", "default": []}), ("--frontier", {"action": "append", "default": []}),
        ("--obligations", {"action": "append", "default": []}), ("--residual", {"default": ""}),
        ("--reopen-if", {"default": ""}), ("--actor", {"default": "agent"}), ("--branch", {"default": "main"}),
    )
    _since_args = (("base_commit", {}), ("--branch", {"default": "main"}), ("--max-tokens", {"type": int, "default": 300}))
    for bname, bargs in (
        ("commit", (("--branch", {"default": "main"}), ("--actor", {"default": "agent"}), ("--message", {"default": ""}),
                    ("--nodes", {"action": "append", "default": []}), ("--edges", {"action": "append", "default": []}))),
        ("merge", (("source_branch", {}), ("--target-branch", {"default": "main"}), ("--actor", {"default": "coordinator"}), ("--message", {"default": ""}))),
        ("since", _since_args), ("since-commit", _since_args),
        ("checkpoint-save", (("--goal", {"required": True}), *_cp_common)),
        ("checkpoint-load", (("--checkpoint-id", {"default": ""}), ("--branch", {"default": "main"}), ("--budget", {"type": int, "default": 450}))),
        ("checkpoint", (("--goal", {"default": ""}), ("--checkpoint-id", {"default": ""}), ("--budget", {"type": int, "default": 450}), *_cp_common)),
    ):
        sp_b = sub.add_parser(bname, help=f"Epistemic bus `{bname}` operation.")
        _add_common_flags(sp_b, with_snapshot=False)
        for fl, kw in bargs:
            sp_b.add_argument(fl, **kw)

    sp_exp = sub.add_parser("export", help="Run a fail-closed export adapter with semantic-loss manifest.")
    _add_common_flags(sp_exp)
    sp_exp.add_argument("--format", "-f", required=True, choices=sorted(_EXPORT_FORMATS))
    sp_exp.add_argument("--out", "-o", type=Path, default=None, help="Write JSON output to file")
    sp_exp.add_argument("--strict", action="store_true", help="Exit 2 when manifest overall == BLOCKED")

    sp_aud = sub.add_parser("audit", help="Run Duhem-Quine attribution & minimal conflict hitting sets.")
    _add_common_flags(sp_aud)
    sp_aud.add_argument("--assessment", action="append", default=[], help="Assessment node ID(s) (default: all)")
    sp_aud.add_argument("--max-set-size", type=int, default=4, help="Max hitting-set cardinality")
    sp_aud.add_argument("--include-unlinked", action="store_true", help="Include UNLINKED_STUB assessments without target/assumption edges")

    sp_q = sub.add_parser("search", help="Full-text FTS5 search over the graph projection.")
    _add_common_flags(sp_q)
    sp_q.add_argument("query", help="Search query")
    sp_q.add_argument("--limit", type=int, default=20, help="Max hits")

    sp_pin = sub.add_parser("pin", help="Pin an immutable graph snapshot.")
    _add_common_flags(sp_pin, with_snapshot=False)
    sp_pin.add_argument("--label", default="", help="Optional snapshot label")

    sp_ver = sub.add_parser("verify", help="Verify content-addressed node/edge/blob SHA-256 integrity.")
    _add_common_flags(sp_ver, with_snapshot=False, with_text=True)

    sp_reb = sub.add_parser("rebuild-index", help="Atomically rebuild derived SQLite indexes (`node_meta`, `node_families`, edge indexes) from JSONL.")
    _add_common_flags(sp_reb, with_snapshot=False)
    return ap


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    lead_graph, norm_argv = _extract_leading_graph(raw_argv)
    ap = _build_parser()
    try:
        args = ap.parse_args(norm_argv)
    except SystemExit as exc:
        return int(exc.code or 0)

    is_readonly = args.cmd in _READONLY_CMDS
    explicit_g = args.graph or lead_graph
    gdir = _safe_resolve(explicit_g) if explicit_g else _default_graph_dir(readonly=is_readonly)
    text_cmd = args.cmd if getattr(args, "text", False) else ""
    snap = getattr(args, "snapshot", None)
    try:
        if args.cmd == "analogy":
            q_txt = str(args.query or "").strip()
            if not q_txt:
                _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "analogy requires a non-empty query"}, err=True)
                return 2
            if int(args.limit) < 1:
                _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "--limit must be >= 1"}, err=True)
                return 2
            try:
                proj = _safe_resolve(_ws.discover_workspace()["project_root"])
            except OSError:
                proj = None
            gdirs = _can.resolve_graph_dirs(
                project_root=proj, explicit=explicit_g, profile_store_root=_profile_tracekb_root(), include_local=True,
            )
            if not gdirs:
                _emit({
                    "ok": False, "error": "GRAPH_NOT_FOUND",
                    "detail": "No context graph found (set --graph, RDS_TRACEKB_GRAPH, RDS_TRACEKB_ROOT, or init .rds/context_graph)",
                }, err=True)
                return 2
            merged: list[dict[str, Any]] = []
            seen_keys: set[tuple[str, str]] = set()
            q_fams: list[str] = []
            scanned_total, elapsed_total = 0, 0.0
            healthy_roots: list[str] = []
            skipped_graphs: list[dict[str, str]] = []
            for gd in gdirs:
                try:
                    g_cur = _cg.ContextGraph(gd, auto_init=False, read_only=True)
                    r_cur = _can.find_cross_domain_analogies(
                        g_cur, q_txt, exclude_project=args.exclude_project,
                        current_assumptions=tuple(args.assumption), limit=int(args.limit), snapshot=snap,
                    )
                except Exception as exc:
                    skipped_graphs.append({"graph_root": str(gd), "error": f"{type(exc).__name__}:{exc}"})
                    continue
                healthy_roots.append(str(gd))
                if not q_fams:
                    q_fams = list(r_cur.get("query_families") or [])
                scanned_total += int(r_cur.get("candidates_scanned") or 0)
                elapsed_total += float(r_cur.get("elapsed_ms") or 0.0)
                for item in r_cur.get("analogies") or []:
                    key = (str(item.get("source_project") or "").casefold(), str(item.get("logical_id") or item.get("node_id") or ""))
                    if key not in seen_keys:
                        seen_keys.add(key)
                        merged.append(item)
            if not healthy_roots:
                _emit({"ok": False, "error": "ALL_GRAPHS_FAILED", "skipped_graphs": skipped_graphs}, err=True)
                return 2
            merged.sort(key=lambda x: (-float(x.get("score") or 0.0), str(x.get("logical_id") or "")))
            merged = merged[: int(args.limit)]
            out_payload: dict[str, Any] = {
                "ok": True, "graph_roots": healthy_roots, "graph_root": healthy_roots[0],
                "query": q_txt, "exclude_project": args.exclude_project, "query_families": q_fams,
                "count": len(merged), "analogies": merged,
                "candidates_scanned": scanned_total, "elapsed_ms": round(elapsed_total, 2),
            }
            if skipped_graphs:
                out_payload["skipped_graphs"] = skipped_graphs
            _emit(out_payload, text_cmd=text_cmd)
            return 0
        if is_readonly and (gdir is None or not _has_graph_files(gdir)):
            _emit({
                "ok": False, "error": "GRAPH_NOT_FOUND",
                "detail": "No initialized context graph found (set --graph, RDS_CONTEXT_GRAPH, RDS_TRACEKB_GRAPH, RDS_TRACEKB_ROOT, or run `rds memory graph init`).",
                "graph_root": str(gdir) if gdir is not None else str(explicit_g or ""),
            }, err=True)
            return 2
        if gdir is None:
            _emit({"ok": False, "error": "GRAPH_NOT_FOUND", "detail": "Unable to resolve context graph path"}, err=True)
            return 2
        if args.cmd == "rebuild-index" and not (gdir / "nodes.jsonl").is_file():
            _emit({
                "ok": False, "error": "GRAPH_NOT_FOUND",
                "detail": "Cannot rebuild index: nodes.jsonl not found in graph directory.",
                "graph_root": str(gdir),
            }, err=True)
            return 2
        write_cmds = (
            "init", "record", "apply", "run", "add-node", "add-edge", "import-tracekb", "capture-link",
            "ingest-run", "scan-project", "ingest-obelisk", "ingest-math-catalog", *_BUS_WRITE_CMDS,
        )
        graph = _cg.ContextGraph(gdir, auto_init=(args.cmd in write_cmds), read_only=is_readonly)
        if args.cmd in _BUS_CMDS:
            is_cp = args.cmd == "checkpoint"
            args.bus_cmd = ("checkpoint-save" if (is_cp and getattr(args, "goal", "")) else ("checkpoint-load" if is_cp else args.cmd))
            _emit({"graph_root": str(gdir), **_cbus.handle_bus_cli(args, graph)})
            return 0
        if args.cmd == "init":
            info = graph.init()
            _emit({"ok": True, "root": str(gdir), "init": info, "stats": graph.stats()})
            return 0
        if args.cmd == "record":
            txt_clean = str(args.text or "").strip()
            if not txt_clean:
                _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "record requires non-empty --text"}, err=True)
                return 2
            src_url = ""
            if args.source_url is not None:
                src_url = str(args.source_url).strip()
                if not src_url:
                    _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "--source-url cannot be blank"}, err=True)
                    return 2
                if args.status == "verified":
                    _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "external --source-url claim cannot use --status verified without local replication"}, err=True)
                    return 2
                if args.kind == "hard_core":
                    _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "external --source-url claim cannot be recorded as hard_core"}, err=True)
                    return 2
                if args.refutes:
                    _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "external --source-url claim cannot use --refutes without local replication"}, err=True)
                    return 2
            eff_status = args.status or ("unverified" if src_url else _DEFAULT_RECORD_STATUS.get(args.kind, "open"))
            assumptions: list[str] = []
            for raw_a in args.assumption:
                ca = str(raw_a or "").strip()
                if not ca:
                    _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "--assumption cannot be blank"}, err=True)
                    return 2
                assumptions.append(ca)
            refutes_items: list[tuple[str, str]] = []
            depends_items: list[tuple[str, str]] = []
            missing_refs: list[str] = []
            for flag_name, raw_list, out_list in (("--refutes", args.refutes, refutes_items), ("--depends-on", args.depends_on, depends_items)):
                for raw_r in raw_list:
                    cr = str(raw_r or "").strip()
                    if not cr:
                        _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": f"{flag_name} cannot be blank"}, err=True)
                        return 2
                    rid = _resolve_existing_node_id(graph, cr)
                    if rid is None:
                        missing_refs.append(cr)
                    else:
                        rnd = graph.get_node(rid)
                        out_list.append((rid, rnd.logical_id if rnd is not None else ""))
            if missing_refs:
                _emit({"ok": False, "error": "NODE_NOT_FOUND", "missing": missing_refs}, err=True)
                return 2
            ev_items: list[tuple[str, str, Any]] = []
            missing_ev: list[str] = []
            for raw_e in args.evidence:
                ce = str(raw_e or "").strip()
                if not ce:
                    _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "--evidence cannot be blank"}, err=True)
                    return 2
                rid = _resolve_existing_node_id(graph, ce)
                if rid is not None:
                    ev_nd = graph.get_node(rid)
                    ev_items.append(("node", rid, ev_nd.logical_id if ev_nd is not None else ""))
                else:
                    ep = Path(ce).expanduser()
                    if ep.is_file():
                        raw_ev = ep.read_bytes()
                        ev_items.append(("file", ep.name, (raw_ev, hashlib.sha256(raw_ev).hexdigest())))
                    else:
                        missing_ev.append(ce)
            if missing_ev:
                _emit({"ok": False, "error": "EVIDENCE_NOT_FOUND", "missing": missing_ev}, err=True)
                return 2
            prog_ref = ""
            if args.programme is not None:
                pr_clean = str(args.programme).strip()
                if not pr_clean:
                    _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "--programme cannot be blank"}, err=True)
                    return 2
                pid = _resolve_existing_node_id(graph, pr_clean)
                if pid is None:
                    _emit({"ok": False, "error": "NODE_NOT_FOUND", "missing": [pr_clean]}, err=True)
                    return 2
                pnd = graph.get_node(pid)
                if not _cl._is_programme_node(pnd):  # noqa: SLF001
                    _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": f"NOT_A_PROGRAMME_NODE:{pr_clean}"}, err=True)
                    return 2
                prog_ref = pid
            proj_name = str(args.project or "").strip() or (Path(_ws.discover_workspace()["project_root"]).name or "global")
            rec = _ci.record_structured_item(
                graph, kind=args.kind, text=txt_clean, status=eff_status, project=proj_name,
                assumptions=assumptions, evidence_items=ev_items, source_url=src_url,
                programme_ref=prog_ref, exact_id_only=False,
                refutes_items=refutes_items, depends_on_items=depends_items,
                strict_edges=bool(args.strict_edges), root_observation=bool(args.root_observation),
            )
            out_rec: dict[str, Any] = {"ok": True, "graph_root": str(gdir), **rec}
            want_mirror = bool(args.mirror_global) or (os.environ.get("RDS_GRAPH_MIRROR_GLOBAL", "").strip().lower() in ("1", "true", "yes"))
            if want_mirror:
                try:
                    g_cands = _can.resolve_graph_dirs(project_root=None, explicit=None, profile_store_root=_profile_tracekb_root(), include_local=False)
                    if not g_cands:
                        out_rec["mirror"] = {"ok": False, "warning": "GLOBAL_GRAPH_NOT_CONFIGURED"}
                    elif g_cands[0].resolve() == gdir.resolve():
                        out_rec["mirror"] = {"ok": True, "skipped": "same_as_local", "graph_root": str(g_cands[0])}
                    else:
                        m_res = _ci.record_structured_item(
                            _cg.ContextGraph(g_cands[0], auto_init=False), kind=args.kind, text=txt_clean,
                            status=eff_status, project=proj_name, assumptions=assumptions, evidence_items=ev_items,
                            source_url=src_url, programme_ref=prog_ref, exact_id_only=True,
                            refutes_items=refutes_items, depends_on_items=depends_items,
                            strict_edges=bool(args.strict_edges), root_observation=bool(args.root_observation),
                        )
                        out_rec["mirror"] = {
                            "ok": True, "graph_root": str(g_cands[0]), "node_id": m_res["node_id"],
                            "reused": m_res["reused"], "version": m_res["version"],
                            "edges_wired": m_res["edges_wired"], "skipped_refs": m_res["skipped_refs"],
                        }
                except Exception as exc:
                    out_rec["mirror"] = {"ok": False, "warning": f"{type(exc).__name__}:{exc}"}
            _emit(out_rec)
            return 0
        if args.cmd == "add-node":
            payload: Any = None
            if args.payload_file is not None:
                payload = json.loads(args.payload_file.read_text(encoding="utf-8-sig"))
            elif args.payload is not None:
                payload = _parse_json_or_str(args.payload)
            raw_bytes: bytes | None = None
            if args.raw_file is not None:
                raw_bytes = args.raw_file.read_bytes()
            elif args.text is not None:
                raw_bytes = args.text.encode("utf-8")
            attrs = _parse_json_dict(args.attrs, flag="--attrs")
            nd = graph.add_node(
                logical_id=args.logical_id, valid_time=args.valid_time, media_type=args.media_type,
                payload=payload, raw_bytes=raw_bytes, tags=tuple(args.tag),
                span=tuple(args.span) if args.span else None, attrs=attrs,
            )
            _emit({"ok": True, "node": nd.to_dict()})
            return 0
        if args.cmd == "add-edge":
            src_id = _resolve_existing_node_id(graph, args.src)
            dst_id = _resolve_existing_node_id(graph, args.dst)
            missing = [ref for ref, rid in ((args.src, src_id), (args.dst, dst_id)) if rid is None]
            if missing:
                _emit({"ok": False, "error": "NODE_NOT_FOUND", "missing": missing}, err=True)
                return 2
            assert src_id is not None and dst_id is not None
            rev: int | str = int(args.revision) if str(args.revision).isdigit() else str(args.revision)
            edge = graph.add_edge(
                src_id, dst_id, args.kind, role=args.role,
                scope=_parse_json_or_str(args.scope), revision=rev,
                qualifiers=_parse_json_dict(args.qualifiers, flag="--qualifiers"),
            )
            _emit({"ok": True, "edge": edge.to_dict()})
            return 0
        if args.cmd == "import-tracekb":
            src_raw = args.source or args.source_opt
            if not src_raw:
                raise ValueError("import-tracekb requires <tracekb_root> or --source <tracekb_root>")
            res = _ca.import_tracekb_dir(graph, Path(src_raw).expanduser().resolve())
            _emit({"ok": True, "graph_root": str(gdir), **res})
            return 0
        if args.cmd == "capture-link":
            if args.raw_file is not None: raw_bytes = args.raw_file.read_bytes()
            elif args.text is not None: raw_bytes = args.text.encode("utf-8")
            else:
                _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "capture-link requires --file or --text"}, err=True)
                return 2
            derived_ids, missing_der = [], []
            for dref in args.derived_from:
                (derived_ids.append(rid) if (rid := _resolve_existing_node_id(graph, dref)) is not None else missing_der.append(dref))
            if missing_der:
                _emit({"ok": False, "error": "NODE_NOT_FOUND", "missing": missing_der}, err=True)
                return 2
            res = _ci.capture_external_link(
                graph, args.uri, raw_bytes, retrieved_at=args.retrieved_at, link_kind=args.link_kind,
                etag=args.etag, commit_sha=args.commit_sha, version=args.version,
                span=tuple(args.span) if args.span else None, derived_from_ids=tuple(derived_ids),
                title=args.title, tags=tuple(args.tag),
            )
            _emit({"ok": True, "graph_root": str(gdir), **res})
            return 0
        if args.cmd == "ingest-run":
            if args.run_meta is None and args.results is None and args.lean_receipt is None:
                _emit({"ok": False, "error": "MISSING_ARTIFACT_INPUT", "detail": "ingest-run requires --run-meta, --results, or --lean-receipt"}, err=True)
                return 2
            repo_root = args.repo_root.expanduser().resolve() if args.repo_root else Path(_ws.discover_workspace()["project_root"]).resolve()
            lean_rcpt: Any = None
            if args.lean_receipt is not None:
                cand_p = Path(args.lean_receipt).expanduser()
                lean_rcpt = cand_p.resolve() if cand_p.is_file() else _parse_json_dict(args.lean_receipt, flag="--lean-receipt")
            resolved_refs: list[str] = []
            for dref in args.data_ref:
                rid = _resolve_existing_node_id(graph, dref)
                resolved_refs.append(rid if rid is not None else dref)
            res = _ci.ingest_run_artifact(
                graph, repo_root=repo_root, run_meta_path=args.run_meta, results_path=args.results,
                mode=args.mode, data_refs=tuple(resolved_refs), commit_sha=args.commit_sha,
                lean_receipt=lean_rcpt, logical_prefix=args.logical_prefix,
            )
            has_errors = bool(res.get("errors"))
            _emit({"ok": (not has_errors), "graph_root": str(gdir), **res}, err=has_errors)
            return 2 if has_errors else 0
        if args.cmd == "scan-project":
            proj_raw = args.project_root or args.project_root_opt
            proj = Path(proj_raw).expanduser().resolve() if proj_raw else Path(_ws.discover_workspace()["project_root"]).resolve()
            res = _ci.scan_project_artifacts(
                graph, proj, max_commits=args.max_commits, include_fingerprints=bool(args.include_fingerprints)
            )
            _emit({"ok": True, "graph_root": str(gdir), **res})
            return 0
        if args.cmd == "ingest-obelisk":
            if args.sessions_json is not None:
                decoded = json.loads(args.sessions_json)
            else:
                if (src_p := args.source_file or (Path(args.source) if args.source else None)) is None:
                    _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "ingest-obelisk requires <source>, --file, or --sessions-json"}, err=True)
                    return 2
                raw_txt = src_p.expanduser().resolve().read_text(encoding="utf-8-sig").strip()
                try:
                    decoded = json.loads(raw_txt) if raw_txt.startswith(("[", "{")) else [json.loads(ln) for ln in raw_txt.split("\n") if ln.strip()]
                except json.JSONDecodeError:
                    decoded = [json.loads(ln) for ln in raw_txt.split("\n") if ln.strip()]
            sessions = decoded if isinstance(decoded, list) else ([decoded] if isinstance(decoded, dict) else [])
            _emit({"ok": True, "graph_root": str(gdir), **_ci.ingest_obelisk_sessions(graph, sessions)})
            return 0
        if args.cmd == "challenge":
            items = _cl.generate_challenge_prompts(graph, snapshot=snap)
            _emit({"ok": True, "graph_root": str(gdir), "snapshot": snap, "count": len(items), "challenges": items}, text_cmd=text_cmd)
            return 0
        if args.cmd == "programme":
            if (prog_raw := args.programme if args.programme is not None else args.programme_opt) is None:
                _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "programme requires <programme_node_id> or --node <id>"}, err=True)
                return 2
            if (pid := _resolve_existing_node_id(graph, prog_raw, snapshot=snap)) is None:
                _emit({"ok": False, "error": "NODE_NOT_FOUND", "missing": [prog_raw]}, err=True)
                return 2
            _emit({"ok": True, **_cl.evaluate_programme_health(graph, pid, snapshot=snap)}, text_cmd=text_cmd)
            return 0
        if args.cmd == "ingest-math-catalog":
            res = _can.ingest_math_tool_catalog(graph, Path(args.catalog).expanduser().resolve(), catalog_tag=args.tag)
            _emit({"ok": True, "graph_root": str(gdir), **res})
            return 0
        if args.cmd == "stats":
            if args.assessment is not None:
                aid = _resolve_existing_node_id(graph, args.assessment, snapshot=snap)
                if aid is None:
                    _emit({"ok": False, "error": "ASSESSMENT_NOT_FOUND", "assessment": args.assessment}, err=True)
                    return 2
                res = _cs.evaluate_statistical_lens(graph, aid, snapshot=snap, alpha=args.alpha, test_index=args.test_index)
                _emit({"ok": True, **res}, text_cmd=text_cmd)
                return 0
            _emit({"ok": True, "graph_root": str(gdir), "stats": graph.stats(snapshot=snap), "integrity": graph.verify_integrity()}, text_cmd=text_cmd)
            return 0
        if args.cmd == "blast":
            target_raw = args.node if args.node is not None else args.node_opt
            if target_raw is None:
                _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "blast requires <tainted_node_id> or --node <tainted_node_id>"}, err=True)
                return 2
            tid = _resolve_existing_node_id(graph, target_raw, snapshot=snap)
            if tid is None:
                _emit({"ok": False, "error": "NODE_NOT_FOUND", "missing": [target_raw]}, err=True)
                return 2
            res = _cl.compute_blast_radius(
                graph, tid, scope=_parse_json_or_str(args.scope),
                revision_payload=_parse_json_dict(args.revision, flag="--revision"), snapshot=snap,
            )
            _emit({"ok": True, **res}, text_cmd=text_cmd)
            return 0
        if args.cmd == "context":
            gid = _resolve_node_ref(graph, args.goal, snapshot=snap) if args.goal else ""
            res = _cl.build_active_context(graph, snapshot=snap, goal_id=gid, max_tokens=args.max_tokens)
            _emit({"ok": True, **res}, text_cmd=text_cmd)
            return 0
        if args.cmd == "pack":
            if int(args.budget) < 1:
                _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "--budget must be >= 1"}, err=True)
                return 2
            res = _cl.compile_working_context_pack(graph, task=args.task, budget=int(args.budget), snapshot=snap)
            if args.json:
                _emit({"ok": True, "graph_root": str(gdir), "client": args.client, **res})
            elif args.client == "agy":
                print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": res["rendered"]}}]} if res["rendered"] else {}, ensure_ascii=False))
            elif args.client == "claude":
                hook_out = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": res["rendered"]}} if res["rendered"] else {}
                print(json.dumps(hook_out, ensure_ascii=False))
            else:
                sys.stdout.write(res["rendered"])
            return 0
        if args.cmd == "apply":
            src_arg = str(args.source if args.source is not None else "-")
            if src_arg == "-":
                raw_txt = sys.stdin.read()
            else:
                try:
                    sp = Path(src_arg).expanduser() if ("\n" not in src_arg and '"' not in src_arg) else None
                    raw_txt = sp.read_text(encoding="utf-8-sig") if (sp is not None and sp.is_file()) else src_arg
                except OSError:
                    raw_txt = src_arg
            proj_name = str(args.project or "").strip() or (Path(_ws.discover_workspace()["project_root"]).name or "global")
            want_mirror = bool(args.mirror_global) or (os.environ.get("RDS_GRAPH_MIRROR_GLOBAL", "").strip().lower() in ("1", "true", "yes"))
            _emit({"graph_root": str(gdir), **_cline.apply_ctx_lines(graph, raw_txt, project=proj_name, mirror_global=want_mirror)})
            return 0
        if args.cmd == "run":
            has_cmd, has_argv, has_rcpt = bool(str(args.run_cmd or "").strip()), bool(args.argv), (args.receipt is not None)
            if sum((has_cmd, has_argv, has_rcpt)) != 1:
                _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "run requires exactly one of --cmd, --argv, or --receipt"}, err=True)
                return 2
            rcpt_obj: dict[str, Any] = {}
            if has_rcpt:
                if not isinstance(raw_rcpt := json.loads(args.receipt.expanduser().read_text(encoding="utf-8-sig")), dict):
                    _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "--receipt must decode to a JSON object"}, err=True)
                    return 2
                rcpt_obj = raw_rcpt
            claim_ref, spec_ref = str(args.claim or rcpt_obj.get("claim_id") or "").strip(), str(args.spec or rcpt_obj.get("spec_id") or "").strip()
            if not (claim_ref or args.depends or spec_ref):
                _emit({"ok": False, "error": "CLI_USAGE_ERROR", "detail": "run requires at least one of --claim, --depends, or --spec"}, err=True)
                return 2
            cid, dep_ids, spec_id, missing_r, inline_claim_txt, claim_created = "", [], "", [], "", False
            if claim_ref:
                if (cid_r := _resolve_existing_node_id(graph, claim_ref)) is not None:
                    if _clb.FastLabeler(graph).describe(cid_r).get("untrusted"):
                        _emit({"ok": False, "error": "UNTRUSTED_CLAIM_FORBIDDEN", "claim_id": cid_r}, err=True)
                        return 2
                    cid = cid_r
                elif not claim_ref.startswith("@") and (" " in claim_ref or claim_ref.lower().startswith("new:")):
                    inline_claim_txt = claim_ref[4:].strip() if claim_ref.lower().startswith("new:") else claim_ref
                    if not inline_claim_txt:
                        missing_r.append(claim_ref)
                else:
                    missing_r.append(claim_ref)
            for dref in args.depends:
                (dep_ids.append(did) if (did := _resolve_existing_node_id(graph, dref)) is not None else missing_r.append(dref))
            if spec_ref:
                if (sid := _resolve_existing_node_id(graph, spec_ref)) is None:
                    missing_r.append(spec_ref)
                else:
                    spec_id = sid
            if missing_r:
                _emit({"ok": False, "error": "NODE_NOT_FOUND", "missing": missing_r}, err=True)
                return 2
            req_par = bool(args.require_parent) or (os.environ.get("RDS_GRAPH_REQUIRE_PARENT", "").strip().lower() in ("1", "true", "yes"))
            if req_par and not (cid or dep_ids or spec_id):
                _emit({"ok": False, "error": "RUN_MISSING_PARENT_EDGE", "detail": "--require-parent requires an existing --claim, --depends, or --spec node"}, err=True)
                return 2
            proj_name = str(args.project or rcpt_obj.get("project") or "").strip() or (Path(_ws.discover_workspace()["project_root"]).name or "global")
            git_head = str(rcpt_obj.get("git_head") or rcpt_obj.get("commit_sha") or "").strip()[:40]
            if not git_head:
                try:
                    gp = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
                    git_head = gp.stdout.strip()[:40] if gp.returncode == 0 else ""
                except OSError:
                    pass
            def _np(v: Any, *, num: bool = False) -> str:
                if v is None: return ""
                if num and not isinstance(v, bool):
                    try:
                        if math.isfinite(fv := float(str(v).strip())): return str(int(fv)) if fv.is_integer() else str(fv)
                    except ValueError: pass
                return str(v).strip()
            def _clean_m(src: dict[str, Any]) -> dict[str, Any]:
                return {
                    str(k): v for k, v in src.items()
                    if str(k) not in ("untrusted_data", "external_status")
                    and not (isinstance(v, (int, float)) and not isinstance(v, bool) and not math.isfinite(float(v)))
                }
            metrics, out_txt, err_txt = {}, "", ""
            if has_rcpt:
                rc, elapsed_ms = int(rcpt_obj.get("returncode", 0)), float(rcpt_obj.get("elapsed_ms", 0.0))
                cmd_disp = str(rcpt_obj.get("cmd") or f"receipt:{args.receipt.name}")
                nest = rcpt_obj["metrics"] if isinstance(rcpt_obj.get("metrics"), dict) else None
                metrics = _clean_m(nest if nest is not None else rcpt_obj)
                for pk in ("split_hash", "budget"):
                    is_n = (pk == "budget")
                    tv, nv = _np(rcpt_obj.get(pk), num=is_n), (_np(nest.get(pk), num=is_n) if nest is not None else "")
                    if tv and nv and tv != nv:
                        _emit({"ok": False, "error": "PROTOCOL_FIELD_CONFLICT", "detail": f"top-level {pk} conflicts with metrics.{pk}"}, err=True)
                        return 2
                    if tv and not nv:
                        metrics[pk] = rcpt_obj[pk]
                for pk in ("verdict", "outcome", "passed"):
                    if pk in rcpt_obj and pk not in metrics:
                        metrics[pk] = rcpt_obj[pk]
            else:
                cmd_disp, t0 = (" ".join(args.argv) if has_argv else str(args.run_cmd).strip()), time.perf_counter()
                try:
                    proc = subprocess.run(
                        args.argv if has_argv else str(args.run_cmd), shell=not has_argv, capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=max(1, int(args.timeout)),
                    )
                    rc, out_txt, err_txt = int(proc.returncode), proc.stdout or "", proc.stderr or ""
                except subprocess.TimeoutExpired:
                    rc, out_txt, err_txt = 124, "", f"TIMEOUT_EXPIRED:{args.timeout}s"
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                if non_empty := [ln.strip() for ln in out_txt.splitlines() if ln.strip()]:
                    try:
                        if isinstance(last_obj := json.loads(non_empty[-1]), dict):
                            metrics = _clean_m(last_obj)
                    except ValueError:
                        pass
            obs_sh, obs_bg = _np(metrics.get("split_hash")), _np(metrics.get("budget"), num=True)
            cli_sh, cli_bg = _np(args.split_hash), _np(args.budget, num=True)
            if (cli_sh and obs_sh and cli_sh != obs_sh) or (cli_bg and obs_bg and cli_bg != obs_bg):
                _emit({"ok": False, "error": "PROTOCOL_FIELD_CONFLICT", "detail": "CLI --split-hash/--budget conflicts with observed metrics"}, err=True)
                return 2
            sh_val, bg_val, rel_role = (cli_sh or obs_sh), (cli_bg or obs_bg), ""
            if rc == 0:
                v_raw = str(args.verdict or metrics.get("verdict") or metrics.get("outcome") or "").strip().lower()
                if v_raw in ("pass", "passed", "support", "supported", "confirm", "confirmed") or (not v_raw and metrics.get("passed") is True):
                    rel_role = "supports"
                elif v_raw in ("fail", "failed", "reject", "rejected", "refute", "refuted") or (not v_raw and metrics.get("passed") is False):
                    rel_role = "refutes"
            env_sha = hashlib.sha256(f"{sys.version_info[:3]}|{sys.platform}|{Path.cwd()}".encode("utf-8", errors="replace")).hexdigest()[:16]
            r_pay: dict[str, Any] = {
                "kind": "run", "status": ("pass" if (rc == 0 and rel_role) else "open"), "project": proj_name,
                "text": f"run({rel_role or ('ERR rc=' + str(rc) if rc else 'unvoted')}) {cmd_disp[:80]}",
                "cmd": cmd_disp[:240], "returncode": rc, "elapsed_ms": elapsed_ms, "git_head": git_head,
                "op": "graph.run", "code_sha": git_head, "env_sha": env_sha, "wall_ms": elapsed_ms, "exit": rc,
                **({"metrics": metrics} if metrics else {}), **({"split_hash": sh_val} if sh_val else {}), **({"budget": bg_val} if bg_val else {}),
            }
            with graph.batch():
                if inline_claim_txt and not cid:
                    clid = f"claim:{proj_name}:{hashlib.sha256(inline_claim_txt.encode('utf-8')).hexdigest()[:12]}"
                    if prev_c := graph.get_nodes_by_logical_id(clid):
                        cid = prev_c[-1].id
                    else:
                        cpay = {"kind": "claim", "status": "open", "text": inline_claim_txt, "title": inline_claim_txt[:90], "project": proj_name}
                        cid = graph.add_node(logical_id=clid, payload=cpay, tags=("claim", f"project:{proj_name}")).id
                        claim_created = True
                r_lid = f"run:{proj_name}:{hashlib.sha256(f'{cid}:{cmd_disp}:{time.time_ns()}'.encode()).hexdigest()[:12]}"
                rnd = graph.add_node(logical_id=r_lid, payload=r_pay, tags=("run", f"project:{proj_name}"))
                if cid:
                    graph.add_edge(rnd.id, cid, "derived_from" if rel_role else "used", role=rel_role or "target")
                for did in dict.fromkeys(dep_ids):
                    graph.add_edge(rnd.id, did, "used", role="depends_on")
                if spec_id:
                    graph.add_edge(rnd.id, spec_id, "used", role="spec")
            eff_map = graph.effective_state_map([rnd.id, *([cid] if cid else []), *dep_ids])
            run_eff, claim_eff = (eff_map.get(rnd.id) or ("VALID", ""))[0], ((eff_map.get(cid) or ("", ""))[0] if cid else "")
            if args.json:
                _emit({
                    "ok": rc == 0, "graph_root": str(gdir), "run_id": rnd.id, "claim_id": cid, "claim_created": claim_created,
                    "relation": rel_role or "unvoted", "returncode": rc, "elapsed_ms": elapsed_ms, "git_head": git_head,
                    "metrics": metrics, "run_effective_state": run_eff, "claim_effective_state": claim_eff,
                    "claim_taint_root": (eff_map.get(cid) or ("", ""))[1] if cid else "",
                    "stdout_tail": out_txt.strip()[-400:], "stderr_tail": err_txt.strip()[-240:],
                })
            else:
                if out_txt: sys.stdout.write(out_txt if out_txt.endswith("\n") else out_txt + "\n")
                if err_txt: sys.stderr.write(err_txt if err_txt.endswith("\n") else err_txt + "\n")
                print(f"[graph run @{rnd.id[:8]} -> {rel_role or 'unvoted'} @{cid[:8] if cid else 'none'} | run={run_eff} claim={claim_eff or 'n/a'}]")
            return 0 if rc == 0 else (rc if 1 <= rc <= 125 else 1)
        if args.cmd == "export":
            res = _EXPORT_FORMATS[args.format](graph, snapshot=snap)
            overall = str((res.get("manifest") or {}).get("overall") or "")
            if args.out is not None:
                out_p = args.out.expanduser().resolve()
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
                _emit({"ok": True, "format": args.format, "out": str(out_p), "manifest": res.get("manifest")})
            else:
                _emit({"ok": True, "format": args.format, **res})
            return 2 if (args.strict and overall == "BLOCKED") else 0
        if args.cmd == "audit":
            explicit_a = bool(args.assessment)
            if explicit_a:
                resolved_aids, missing_aids = [], []
                for a in args.assessment:
                    (resolved_aids.append(rid) if (rid := _resolve_existing_node_id(graph, a, snapshot=snap)) is not None else missing_aids.append(a))
                if missing_aids:
                    _emit({"ok": False, "error": "ASSESSMENT_NOT_FOUND", "missing": missing_aids}, err=True)
                    return 2
                aids: list[str] | None = resolved_aids
            else:
                aids = None
            all_evals, hitting, failed_ids = _cl.audit_assessments(graph, aids, snapshot=snap, max_set_size=args.max_set_size)
            unlinked = [e for e in all_evals if e["status"] == "UNLINKED_STUB"]
            linked = [e for e in all_evals if e["status"] != "UNLINKED_STUB"]
            shown = all_evals if (explicit_a or args.include_unlinked) else linked
            _emit({
                "ok": True, "graph_root": str(gdir), "snapshot": snap,
                "assessment_count": len(shown), "linked_assessment_count": len(linked),
                "unlinked_stub_count": len(unlinked), "status_counts": dict(sorted(Counter(e["status"] for e in shown).items())),
                "failed_assessment_ids": failed_ids, "hitting_sets": hitting, "assessments": shown,
            }, text_cmd=text_cmd)
            return 0
        if args.cmd == "search":
            hits = graph.search_fts(args.query, limit=args.limit, snapshot=snap)
            lbl = _clb.FastLabeler(graph, snapshot=snap)
            hit_dicts = [dict(h.to_dict() if hasattr(h, "to_dict") else h) for h in hits]
            lbl.prefetch([str(hd.get("id") or "") for hd in hit_dicts])
            ser = [{**hd, "label": (d := lbl.describe(str(hd.get("id") or "")))["label"], "untrusted": d["untrusted"]} for hd in hit_dicts]
            _emit({"ok": True, "query": args.query, "count": len(ser), "hits": ser}, text_cmd=text_cmd)
            return 0
        if args.cmd == "pin":
            _emit({"ok": True, "snapshot": graph.pin_snapshot(label=args.label)})
            return 0
        if args.cmd == "verify":
            res = graph.verify_integrity()
            _emit({"ok": bool(res.get("ok")), **res}, text_cmd=text_cmd)
            return 0 if res.get("ok") else 1
        if args.cmd == "rebuild-index":
            _emit({"ok": True, "graph_root": str(gdir), "rebuilt": graph.rebuild_index()})
            return 0
    except (PermissionError, FileNotFoundError, OSError, sqlite3.OperationalError) as exc:
        if is_readonly and (
            isinstance(exc, (PermissionError, FileNotFoundError))
            or any(tok in str(exc).lower() for tok in ("unable to open database file", "readonly", "permission denied"))
        ):
            _emit({"ok": False, "error": "GRAPH_NOT_FOUND", "detail": str(exc), "graph_root": str(gdir or explicit_g or "")}, err=True)
        else:
            _emit({"ok": False, "error": str(exc)}, err=True)
        return 2
    except (ValueError, KeyError, json.JSONDecodeError, sqlite3.DatabaseError, RecursionError) as exc:
        _emit({"ok": False, "error": str(exc)}, err=True)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
