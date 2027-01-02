"""CLI entrypoint for `rds memory graph` and checkpoint-backed `rds handoff`."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs, profile as _profile, workspace as _ws
from rds.memory import (
    ctx_adapters as _ca, ctx_analogy as _can, ctx_bus as _cbus, ctx_graph as _cg,
    ctx_ingest as _ci, ctx_labels as _clb, ctx_lenses as _cl, ctx_line as _cline, ctx_stats as _cs,
)

_EXPORT_FORMATS = {"prov-json": _ca.export_prov_json, "lean": _ca.export_lean_obligations}
_RECORD_KINDS = ("claim", "dead_end", "decision", "assumption", "pivot", "open_gap", "heuristic", "hard_core")
_RECORD_STATUSES = ("verified", "refuted", "open", "unverified")
_DEFAULT_RECORD_STATUS = {"dead_end": "refuted", "assumption": "unverified", "open_gap": "unverified"}
_BUS_RO = frozenset({"since", "since-commit", "checkpoint-load"})
_BUS_WR = frozenset({"commit", "merge", "checkpoint-save", "checkpoint"})
_BUS_CMDS = _BUS_RO | _BUS_WR
_READONLY_CMDS = frozenset({"stats", "blast", "pack", "audit", "challenge", "programme", "search", "verify", "export", "analogy"}) | _BUS_RO
_WRITE_CMDS = frozenset({
    "init", "record", "apply", "run", "add-node", "add-edge", "import-tracekb", "capture-link",
    "ingest-run", "scan-project", "ingest-obelisk", "ingest-math-catalog", *_BUS_WR,
})


def _safe_resolve(raw: Path | str) -> Path | None:
    try:
        return Path(raw).expanduser().resolve()
    except OSError:
        return None


def _has_graph_files(p: Path | None) -> bool:
    try:
        return p is not None and p.is_dir() and any((p / f).is_file() for f in ("nodes.jsonl", "graph.sqlite"))
    except OSError:
        return False


def _profile_tracekb_root() -> str | None:
    try:
        prof = _profile.load_profile()
        return str(prof["tracekb_root"]).strip() if (isinstance(prof, dict) and str(prof.get("tracekb_root") or "").strip()) else None
    except Exception:
        return None


def _default_graph_dir(*, readonly: bool = False) -> Path | None:
    if env_dir := os.environ.get("RDS_CONTEXT_GRAPH", "").strip():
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
    for env_k, sub in (("RDS_TRACEKB_GRAPH", ""), ("RDS_TRACEKB_ROOT", "graph"), ("", "graph")):
        raw_c = os.environ.get(env_k, "") if env_k else (_profile_tracekb_root() or "")
        if raw_c.strip() and (rp := _safe_resolve(raw_c.strip())) is not None and _has_graph_files(cand := (rp / sub) if sub else rp):
            return cand
    return None


def _parse_json_or_str(raw: str | None) -> Any:
    if raw is None or not (txt := str(raw).strip()):
        return None
    try:
        return json.loads(txt)
    except ValueError:
        return txt


def _parse_json_dict(raw: str | None, *, flag: str) -> dict[str, Any] | None:
    if raw is None or not str(raw).strip():
        return None
    if not isinstance(obj := json.loads(raw), dict):
        raise ValueError(f"{flag} must decode to a JSON object")
    return obj


def _json_safe(obj: Any) -> Any:
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return _json_safe(obj.to_dict())
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return str(obj) if isinstance(obj, Path) else obj


def _emit(payload: dict[str, Any], *, err: bool = False, text_cmd: str = "") -> None:
    stream = sys.stderr if err else sys.stdout
    out = _clb.format_lens_text(text_cmd, _json_safe(payload)) if (text_cmd and not err) else json.dumps(_json_safe(payload), ensure_ascii=False, indent=2)
    print(out, file=stream)


def _fail(error: str, detail: str = "", **extra: Any) -> int:
    _emit({"ok": False, "error": error, **({"detail": detail} if detail else {}), **extra}, err=True)
    return 2


def _proj_name(explicit: str = "") -> str:
    return str(explicit or "").strip() or (Path(_ws.discover_workspace()["project_root"]).name or "global")


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        _fail("CLI_USAGE_ERROR", message)
        raise SystemExit(2)


def _resolve_existing_node_id(graph: _cg.ContextGraph, ref: str, snapshot: str | None = None) -> str | None:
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
    return found if (found := _resolve_existing_node_id(graph, ref, snapshot=snapshot)) is not None else ref


def _extract_leading_graph(argv: list[str]) -> tuple[str | None, list[str]]:
    graph_opt, out, i = None, [], 0
    while i < len(argv):
        tok = argv[i]
        if not out and tok in ("--graph", "-g") and i + 1 < len(argv):
            graph_opt, i = argv[i + 1], i + 2
        elif not out and tok.startswith("--graph="):
            graph_opt, i = tok.split("=", 1)[1], i + 1
        else:
            out.append(tok)
            i += 1
    return graph_opt, out


def _add_flags(sp: argparse.ArgumentParser, flags: tuple[tuple[Any, dict[str, Any]], ...]) -> None:
    for fl, kw in flags:
        sp.add_argument(*(fl if isinstance(fl, tuple) else (fl,)), **kw)


def _build_parser() -> argparse.ArgumentParser:
    ap = _JsonArgumentParser(prog="rds memory graph", description="Structured Scientific Context graph & derived lenses.")
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=_JsonArgumentParser)
    _A = {"action": "append", "default": []}
    _T = {"action": "store_true"}
    _P = {"type": Path, "default": None}
    _N = {"default": None}
    _E = {"default": ""}
    _OPT = {"nargs": "?", "default": None}
    _SPAN = {"nargs": 2, "type": int, "metavar": ("START", "END"), "default": None}
    cp_c = (
        ("--pinned", _A), ("--frontier", _A), ("--obligations", _A), ("--residual", _E),
        ("--reopen-if", _E), ("--actor", {"default": "agent"}), ("--branch", {"default": "main"}),
    )
    sn_c = (("base_commit", {}), ("--branch", {"default": "main"}), ("--max-tokens", {"type": int, "default": 300}))
    specs: tuple[tuple[str, bool, bool | None, tuple[tuple[Any, dict[str, Any]], ...]], ...] = (
        ("init", False, None, ()),
        ("record", False, None, (
            ("--kind", {"required": True, "choices": _RECORD_KINDS}), ("--text", {"required": True}),
            ("--status", {"default": None, "choices": _RECORD_STATUSES}), ("--assumption", _A), ("--project", _E),
            ("--evidence", _A), ("--refutes", _A), ("--depends-on", {"dest": "depends_on", **_A}),
            ("--programme", _N), ("--source-url", _N), ("--strict-edges", _T), ("--root-observation", _T), ("--mirror-global", _T),
        )),
        ("add-node", False, None, (
            ("--logical-id", _E), ("--valid-time", _E), ("--media-type", {"default": "application/json"}),
            ("--payload", _N), ("--payload-file", _P), ("--text", _N), ("--file", {"dest": "raw_file", **_P}),
            ("--tag", _A), ("--attrs", _N), ("--span", _SPAN),
        )),
        ("add-edge", False, None, (
            ("--src", {"required": True}), ("--dst", {"required": True}), ("--kind", {"required": True, "choices": sorted(_cg.VALID_EDGE_KINDS)}),
            ("--role", _E), ("--scope", _N), ("--revision", {"default": "1"}), ("--qualifiers", _N),
        )),
        ("import-tracekb", False, None, (("source", _OPT), ("--source", {"dest": "source_opt", **_N}))),
        ("capture-link", False, None, (
            ("--uri", {"required": True}), ("--retrieved-at", _N), ("--link-kind", {"default": "external_web"}),
            ("--etag", _E), ("--commit-sha", _E), ("--version", _E), ("--text", _N), ("--title", _E),
            ("--derived-from", _A), ("--tag", _A), ("--file", {"dest": "raw_file", **_P}), ("--span", _SPAN),
        )),
        ("ingest-run", False, None, (
            ("--repo-root", _P), ("--run-meta", _P), ("--results", _P), ("--mode", {"default": "exploratory"}),
            ("--data-ref", _A), ("--commit-sha", _E), ("--lean-receipt", _N), ("--logical-prefix", _E),
        )),
        ("scan-project", False, None, (
            ("project_root", _OPT), ("--project-root", {"dest": "project_root_opt", **_N}),
            ("--max-commits", {"type": int, "default": 25}), ("--include-fingerprints", _T),
        )),
        ("ingest-obelisk", False, None, (("source", _OPT), ("--file", {"dest": "source_file", **_P}), ("--sessions-json", _N))),
        ("challenge", True, None, ()),
        ("programme", True, None, (("programme", _OPT), (("--node", "--programme"), {"dest": "programme_opt", **_N}))),
        ("analogy", True, None, (("query", {}), ("--exclude-project", _E), ("--assumption", _A), ("--limit", {"type": int, "default": 3}))),
        ("ingest-math-catalog", False, None, (("catalog", {}), ("--tag", {"default": "math_tool"}))),
        ("stats", True, None, (("--assessment", _N), ("--alpha", {"type": float, "default": None}), ("--test-index", {"type": int, "default": None}))),
        ("blast", True, None, (("node", _OPT), ("--node", {"dest": "node_opt", **_N}), ("--scope", _N), ("--revision", _N))),
        ("pack", True, None, (
            ("--task", _E), ("--budget", {"type": int, "default": 450}),
            ("--client", {"default": "plain", "choices": ("plain", "agy", "claude", "codex", "pi")}),
        )),
        ("apply", False, None, (("source", {"nargs": "?", "default": "-"}), ("--project", _E), ("--mirror-global", _T))),
        ("run", False, None, (
            ("--claim", _E), ("--depends", _A), ("--spec", _E), ("--project", _E), ("--receipt", _P),
            ("--verdict", {"default": "", "choices": ("", "pass", "support", "fail", "reject", "refute", "inconclusive")}),
            ("--timeout", {"type": int, "default": 300}), ("--split-hash", _E), ("--budget", _E),
            ("--require-parent", _T), ("--cmd", {"dest": "run_cmd", **_E}), ("--argv", {"nargs": argparse.REMAINDER, "default": None}),
        )),
        ("commit", False, None, (("--branch", {"default": "main"}), ("--actor", {"default": "agent"}), ("--message", _E), ("--nodes", _A), ("--edges", _A))),
        ("merge", False, None, (("source_branch", {}), ("--target-branch", {"default": "main"}), ("--actor", {"default": "coordinator"}), ("--message", _E))),
        ("since", False, None, sn_c),
        ("since-commit", False, None, sn_c),
        ("checkpoint-save", False, None, (("--goal", {"required": True}), *cp_c)),
        ("checkpoint-load", False, None, (("--checkpoint-id", _E), ("--branch", {"default": "main"}), ("--budget", {"type": int, "default": 450}))),
        ("checkpoint", False, None, (("--goal", _E), ("--checkpoint-id", _E), ("--budget", {"type": int, "default": 450}), *cp_c)),
        ("export", True, None, ((("--format", "-f"), {"required": True, "choices": sorted(_EXPORT_FORMATS)}), (("--out", "-o"), _P), ("--strict", _T))),
        ("audit", True, None, (("--assessment", _A), ("--max-set-size", {"type": int, "default": 4}), ("--include-unlinked", _T))),
        ("search", True, None, (("query", {}), ("--limit", {"type": int, "default": 20}))),
        ("pin", False, None, (("--label", _E),)),
        ("verify", False, True, ()),
        ("rebuild-index", False, None, ()),
    )
    for name, with_snap, with_txt, flags in specs:
        sp = sub.add_parser(name)
        sp.add_argument("--graph", "-g", default=None)
        if with_snap:
            sp.add_argument("--snapshot", default=None)
        sp.add_argument("--json", action="store_true")
        if with_snap if with_txt is None else with_txt:
            sp.add_argument("--text", action="store_true")
        _add_flags(sp, flags)
    return ap


def _cmd_analogy(args: argparse.Namespace, explicit_g: str | None, snap: str | None, text_cmd: str) -> int:
    if not (q_txt := str(args.query or "").strip()):
        return _fail("CLI_USAGE_ERROR", "analogy requires a non-empty query")
    if int(args.limit) < 1:
        return _fail("CLI_USAGE_ERROR", "--limit must be >= 1")
    try:
        proj = _safe_resolve(_ws.discover_workspace()["project_root"])
    except OSError:
        proj = None
    gdirs = _can.resolve_graph_dirs(project_root=proj, explicit=explicit_g, profile_store_root=_profile_tracekb_root(), include_local=True)
    if not gdirs:
        return _fail("GRAPH_NOT_FOUND", "No context graph found (set --graph, RDS_TRACEKB_GRAPH, RDS_TRACEKB_ROOT, or init .rds/context_graph)")
    merged, seen_keys, q_fams = [], set(), []
    scanned_total, elapsed_total, healthy_roots, skipped = 0, 0.0, [], []
    for gd in gdirs:
        try:
            r_cur = _can.find_cross_domain_analogies(
                _cg.ContextGraph(gd, auto_init=False, read_only=True), q_txt,
                exclude_project=args.exclude_project, current_assumptions=tuple(args.assumption), limit=int(args.limit), snapshot=snap,
            )
        except Exception as exc:
            skipped.append({"graph_root": str(gd), "error": f"{type(exc).__name__}:{exc}"})
            continue
        healthy_roots.append(str(gd))
        q_fams = q_fams or list(r_cur.get("query_families") or [])
        scanned_total += int(r_cur.get("candidates_scanned") or 0)
        elapsed_total += float(r_cur.get("elapsed_ms") or 0.0)
        for item in r_cur.get("analogies") or []:
            if (key := (str(item.get("source_project") or "").casefold(), str(item.get("logical_id") or item.get("node_id") or ""))) not in seen_keys:
                seen_keys.add(key)
                merged.append(item)
    if not healthy_roots:
        return _fail("ALL_GRAPHS_FAILED", skipped_graphs=skipped)
    merged = sorted(merged, key=lambda x: (-float(x.get("score") or 0.0), str(x.get("logical_id") or "")))[: int(args.limit)]
    _emit({
        "ok": True, "graph_roots": healthy_roots, "graph_root": healthy_roots[0], "query": q_txt,
        "exclude_project": args.exclude_project, "query_families": q_fams, "count": len(merged), "analogies": merged,
        "candidates_scanned": scanned_total, "elapsed_ms": round(elapsed_total, 2), **({"skipped_graphs": skipped} if skipped else {}),
    }, text_cmd=text_cmd)
    return 0


def _cmd_record(args: argparse.Namespace, graph: _cg.ContextGraph, gdir: Path) -> int:
    if not (txt_clean := str(args.text or "").strip()):
        return _fail("CLI_USAGE_ERROR", "record requires non-empty --text")
    src_url = ""
    if args.source_url is not None:
        src_url = str(args.source_url).strip()
        for bad, msg in (
            (not src_url, "--source-url cannot be blank"),
            (args.status == "verified", "external --source-url claim cannot use --status verified without local replication"),
            (args.kind == "hard_core", "external --source-url claim cannot be recorded as hard_core"),
            (bool(args.refutes), "external --source-url claim cannot use --refutes without local replication"),
        ):
            if bad:
                return _fail("CLI_USAGE_ERROR", msg)
    eff_status = args.status or ("unverified" if src_url else _DEFAULT_RECORD_STATUS.get(args.kind, "open"))
    assumptions = [str(a or "").strip() for a in args.assumption]
    if any(not a for a in assumptions):
        return _fail("CLI_USAGE_ERROR", "--assumption cannot be blank")
    refutes_items, depends_items, missing_refs = [], [], []
    for flag_name, raw_list, out_list in (("--refutes", args.refutes, refutes_items), ("--depends-on", args.depends_on, depends_items)):
        for raw_r in raw_list:
            if not (cr := str(raw_r or "").strip()):
                return _fail("CLI_USAGE_ERROR", f"{flag_name} cannot be blank")
            if (rid := _resolve_existing_node_id(graph, cr)) is None:
                missing_refs.append(cr)
            else:
                rnd = graph.get_node(rid)
                out_list.append((rid, rnd.logical_id if rnd is not None else ""))
    if missing_refs:
        return _fail("NODE_NOT_FOUND", missing=missing_refs)
    ev_items, missing_ev = [], []
    for raw_e in args.evidence:
        if not (ce := str(raw_e or "").strip()):
            return _fail("CLI_USAGE_ERROR", "--evidence cannot be blank")
        if (rid := _resolve_existing_node_id(graph, ce)) is not None:
            ev_nd = graph.get_node(rid)
            ev_items.append(("node", rid, ev_nd.logical_id if ev_nd is not None else ""))
        elif (ep := Path(ce).expanduser()).is_file():
            raw_ev = ep.read_bytes()
            ev_items.append(("file", ep.name, (raw_ev, hashlib.sha256(raw_ev).hexdigest())))
        else:
            missing_ev.append(ce)
    if missing_ev:
        return _fail("EVIDENCE_NOT_FOUND", missing=missing_ev)
    prog_ref = ""
    if args.programme is not None:
        if not (pr_clean := str(args.programme).strip()):
            return _fail("CLI_USAGE_ERROR", "--programme cannot be blank")
        if (pid := _resolve_existing_node_id(graph, pr_clean)) is None:
            return _fail("NODE_NOT_FOUND", missing=[pr_clean])
        if not _cl._is_programme_node(graph.get_node(pid)):  # noqa: SLF001
            return _fail("CLI_USAGE_ERROR", f"NOT_A_PROGRAMME_NODE:{pr_clean}")
        prog_ref = pid
    kw: dict[str, Any] = {
        "kind": args.kind, "text": txt_clean, "status": eff_status, "project": _proj_name(args.project),
        "assumptions": assumptions, "evidence_items": ev_items, "source_url": src_url, "programme_ref": prog_ref,
        "refutes_items": refutes_items, "depends_on_items": depends_items,
        "strict_edges": bool(args.strict_edges), "root_observation": bool(args.root_observation),
    }
    out_rec: dict[str, Any] = {"ok": True, "graph_root": str(gdir), **_ci.record_structured_item(graph, exact_id_only=False, **kw)}
    if bool(args.mirror_global) or _env_truthy("RDS_GRAPH_MIRROR_GLOBAL"):
        try:
            g_cands = _can.resolve_graph_dirs(project_root=None, explicit=None, profile_store_root=_profile_tracekb_root(), include_local=False)
            if not g_cands:
                out_rec["mirror"] = {"ok": False, "warning": "GLOBAL_GRAPH_NOT_CONFIGURED"}
            elif g_cands[0].resolve() == gdir.resolve():
                out_rec["mirror"] = {"ok": True, "skipped": "same_as_local", "graph_root": str(g_cands[0])}
            else:
                m = _ci.record_structured_item(_cg.ContextGraph(g_cands[0], auto_init=False), exact_id_only=True, **kw)
                out_rec["mirror"] = {"ok": True, "graph_root": str(g_cands[0]), **{k: m[k] for k in ("node_id", "reused", "version", "edges_wired", "skipped_refs")}}
        except Exception as exc:
            out_rec["mirror"] = {"ok": False, "warning": f"{type(exc).__name__}:{exc}"}
    _emit(out_rec)
    return 0


def _cmd_run(args: argparse.Namespace, graph: _cg.ContextGraph, gdir: Path) -> int:
    has_cmd, has_argv, has_rcpt = bool(str(args.run_cmd or "").strip()), bool(args.argv), (args.receipt is not None)
    if sum((has_cmd, has_argv, has_rcpt)) != 1:
        return _fail("CLI_USAGE_ERROR", "run requires exactly one of --cmd, --argv, or --receipt")
    rcpt_obj: dict[str, Any] = {}
    if has_rcpt:
        if not isinstance(raw_rcpt := json.loads(args.receipt.expanduser().read_text(encoding="utf-8-sig")), dict):
            return _fail("CLI_USAGE_ERROR", "--receipt must decode to a JSON object")
        rcpt_obj = raw_rcpt
    claim_ref, spec_ref = str(args.claim or rcpt_obj.get("claim_id") or "").strip(), str(args.spec or rcpt_obj.get("spec_id") or "").strip()
    if not (claim_ref or args.depends or spec_ref):
        return _fail("CLI_USAGE_ERROR", "run requires at least one of --claim, --depends, or --spec")
    cid, dep_ids, spec_id, missing_r, inline_claim, claim_created = "", [], "", [], "", False
    if claim_ref:
        if (cid_r := _resolve_existing_node_id(graph, claim_ref)) is not None:
            if _clb.FastLabeler(graph).describe(cid_r).get("untrusted"):
                return _fail("UNTRUSTED_CLAIM_FORBIDDEN", claim_id=cid_r)
            cid = cid_r
        elif not claim_ref.startswith("@") and (" " in claim_ref or claim_ref.lower().startswith("new:")):
            inline_claim = claim_ref[4:].strip() if claim_ref.lower().startswith("new:") else claim_ref
            if not inline_claim:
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
        return _fail("NODE_NOT_FOUND", missing=missing_r)
    if (bool(args.require_parent) or _env_truthy("RDS_GRAPH_REQUIRE_PARENT")) and not (cid or dep_ids or spec_id):
        return _fail("RUN_MISSING_PARENT_EDGE", "--require-parent requires an existing --claim, --depends, or --spec node")
    proj_name = _proj_name(str(args.project or rcpt_obj.get("project") or ""))
    git_head = str(rcpt_obj.get("git_head") or rcpt_obj.get("commit_sha") or "").strip()[:40]
    if not git_head:
        try:
            gp = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
            git_head = gp.stdout.strip()[:40] if gp.returncode == 0 else ""
        except OSError:
            pass

    def _np(v: Any, *, num: bool = False) -> str:
        if v is None:
            return ""
        if num and not isinstance(v, bool):
            try:
                if math.isfinite(fv := float(str(v).strip())):
                    return str(int(fv)) if fv.is_integer() else str(fv)
            except ValueError:
                pass
        return str(v).strip()

    def _clean_m(src: dict[str, Any]) -> dict[str, Any]:
        return {
            str(k): v for k, v in src.items()
            if str(k) not in ("untrusted_data", "external_status") and not (isinstance(v, (int, float)) and not isinstance(v, bool) and not math.isfinite(float(v)))
        }

    metrics, out_txt, err_txt = {}, "", ""
    if has_rcpt:
        rc, elapsed_ms = int(rcpt_obj.get("returncode", 0)), float(rcpt_obj.get("elapsed_ms", 0.0))
        cmd_disp = str(rcpt_obj.get("cmd") or f"receipt:{args.receipt.name}")
        nest = rcpt_obj["metrics"] if isinstance(rcpt_obj.get("metrics"), dict) else None
        metrics = _clean_m(nest if nest is not None else rcpt_obj)
        for pk in ("split_hash", "budget"):
            tv, nv = _np(rcpt_obj.get(pk), num=(pk == "budget")), (_np(nest.get(pk), num=(pk == "budget")) if nest is not None else "")
            if tv and nv and tv != nv:
                return _fail("PROTOCOL_FIELD_CONFLICT", f"top-level {pk} conflicts with metrics.{pk}")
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
    obs_sh, obs_bg, cli_sh, cli_bg = _np(metrics.get("split_hash")), _np(metrics.get("budget"), num=True), _np(args.split_hash), _np(args.budget, num=True)
    if (cli_sh and obs_sh and cli_sh != obs_sh) or (cli_bg and obs_bg and cli_bg != obs_bg):
        return _fail("PROTOCOL_FIELD_CONFLICT", "CLI --split-hash/--budget conflicts with observed metrics")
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
        if inline_claim and not cid:
            clid = f"claim:{proj_name}:{hashlib.sha256(inline_claim.encode('utf-8')).hexdigest()[:12]}"
            if prev_c := graph.get_nodes_by_logical_id(clid):
                cid = prev_c[-1].id
            else:
                c_pay = {"kind": "claim", "status": "open", "text": inline_claim, "title": inline_claim[:90], "project": proj_name}
                cid = graph.add_node(logical_id=clid, payload=c_pay, tags=("claim", f"project:{proj_name}")).id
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
            "claim_taint_root": (eff_map.get(cid) or ("", ""))[1] if cid else "", "stdout_tail": out_txt.strip()[-400:], "stderr_tail": err_txt.strip()[-240:],
        })
    else:
        if out_txt:
            sys.stdout.write(out_txt if out_txt.endswith("\n") else out_txt + "\n")
        if err_txt:
            sys.stderr.write(err_txt if err_txt.endswith("\n") else err_txt + "\n")
        print(f"[graph run @{rnd.id[:8]} -> {rel_role or 'unvoted'} @{cid[:8] if cid else 'none'} | run={run_eff} claim={claim_eff or 'n/a'}]")
    return 0 if rc == 0 else (rc if 1 <= rc <= 125 else 1)


def main(argv: list[str] | None = None) -> int:
    lead_graph, norm_argv = _extract_leading_graph(list(sys.argv[1:] if argv is None else argv))
    try:
        args = _build_parser().parse_args(norm_argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    is_ro, explicit_g = args.cmd in _READONLY_CMDS, (args.graph or lead_graph)
    gdir = _safe_resolve(explicit_g) if explicit_g else _default_graph_dir(readonly=is_ro)
    tcmd, snap = (args.cmd if getattr(args, "text", False) else ""), getattr(args, "snapshot", None)
    try:
        if args.cmd == "analogy":
            return _cmd_analogy(args, explicit_g, snap, tcmd)
        if is_ro and (gdir is None or not _has_graph_files(gdir)):
            return _fail("GRAPH_NOT_FOUND", "No initialized context graph found (set --graph or run `rds memory graph init`).", graph_root=str(gdir or explicit_g or ""))
        if gdir is None:
            return _fail("GRAPH_NOT_FOUND", "Unable to resolve context graph path")
        if args.cmd == "rebuild-index" and not (gdir / "nodes.jsonl").is_file():
            return _fail("GRAPH_NOT_FOUND", "Cannot rebuild index: nodes.jsonl not found in graph directory.", graph_root=str(gdir))
        graph = _cg.ContextGraph(gdir, auto_init=(args.cmd in _WRITE_CMDS), read_only=is_ro)
        if args.cmd in _BUS_CMDS:
            is_cp = args.cmd == "checkpoint"
            args.bus_cmd = "checkpoint-save" if (is_cp and getattr(args, "goal", "")) else ("checkpoint-load" if is_cp else args.cmd)
            _emit({"graph_root": str(gdir), **_cbus.handle_bus_cli(args, graph)})
            return 0
        if args.cmd == "record":
            return _cmd_record(args, graph, gdir)
        if args.cmd == "run":
            return _cmd_run(args, graph, gdir)
        if args.cmd == "init":
            _emit({"ok": True, "root": str(gdir), "init": graph.init(), "stats": graph.stats()})
        elif args.cmd == "add-node":
            pay = json.loads(args.payload_file.read_text(encoding="utf-8-sig")) if args.payload_file else (_parse_json_or_str(args.payload) if args.payload is not None else None)
            raw_b = args.raw_file.read_bytes() if args.raw_file else (args.text.encode("utf-8") if args.text is not None else None)
            nd = graph.add_node(
                logical_id=args.logical_id, valid_time=args.valid_time, media_type=args.media_type, payload=pay,
                raw_bytes=raw_b, tags=tuple(args.tag), span=tuple(args.span) if args.span else None, attrs=_parse_json_dict(args.attrs, flag="--attrs"),
            )
            _emit({"ok": True, "node": nd.to_dict()})
        elif args.cmd == "add-edge":
            sid, did = _resolve_existing_node_id(graph, args.src), _resolve_existing_node_id(graph, args.dst)
            if miss := [ref for ref, rid in ((args.src, sid), (args.dst, did)) if rid is None]:
                return _fail("NODE_NOT_FOUND", missing=miss)
            assert sid is not None and did is not None
            rev: int | str = int(args.revision) if str(args.revision).isdigit() else str(args.revision)
            edge = graph.add_edge(
                sid, did, args.kind, role=args.role, scope=_parse_json_or_str(args.scope),
                revision=rev, qualifiers=_parse_json_dict(args.qualifiers, flag="--qualifiers"),
            )
            _emit({"ok": True, "edge": edge.to_dict()})
        elif args.cmd == "import-tracekb":
            if not (src_raw := args.source or args.source_opt):
                raise ValueError("import-tracekb requires <tracekb_root> or --source <tracekb_root>")
            _emit({"ok": True, "graph_root": str(gdir), **_ca.import_tracekb_dir(graph, Path(src_raw).expanduser().resolve())})
        elif args.cmd == "capture-link":
            raw_b = args.raw_file.read_bytes() if args.raw_file is not None else (args.text.encode("utf-8") if args.text is not None else None)
            if raw_b is None:
                return _fail("CLI_USAGE_ERROR", "capture-link requires --file or --text")
            dids, miss = [], []
            for dref in args.derived_from:
                (dids.append(rid) if (rid := _resolve_existing_node_id(graph, dref)) is not None else miss.append(dref))
            if miss:
                return _fail("NODE_NOT_FOUND", missing=miss)
            res = _ci.capture_external_link(
                graph, args.uri, raw_b, retrieved_at=args.retrieved_at, link_kind=args.link_kind, etag=args.etag,
                commit_sha=args.commit_sha, version=args.version, span=tuple(args.span) if args.span else None,
                derived_from_ids=tuple(dids), title=args.title, tags=tuple(args.tag),
            )
            _emit({"ok": True, "graph_root": str(gdir), **res})
        elif args.cmd == "ingest-run":
            if args.run_meta is None and args.results is None and args.lean_receipt is None:
                return _fail("MISSING_ARTIFACT_INPUT", "ingest-run requires --run-meta, --results, or --lean-receipt")
            repo_r = args.repo_root.expanduser().resolve() if args.repo_root else Path(_ws.discover_workspace()["project_root"]).resolve()
            l_rcpt = None
            if args.lean_receipt is not None:
                cand_p = Path(args.lean_receipt).expanduser()
                l_rcpt = cand_p.resolve() if cand_p.is_file() else _parse_json_dict(args.lean_receipt, flag="--lean-receipt")
            refs = tuple(rid if (rid := _resolve_existing_node_id(graph, d)) is not None else d for d in args.data_ref)
            res = _ci.ingest_run_artifact(
                graph, repo_root=repo_r, run_meta_path=args.run_meta, results_path=args.results, mode=args.mode,
                data_refs=refs, commit_sha=args.commit_sha, lean_receipt=l_rcpt, logical_prefix=args.logical_prefix,
            )
            has_e = bool(res.get("errors"))
            _emit({"ok": not has_e, "graph_root": str(gdir), **res}, err=has_e)
            return 2 if has_e else 0
        elif args.cmd == "scan-project":
            pr = args.project_root or args.project_root_opt
            proj = Path(pr).expanduser().resolve() if pr else Path(_ws.discover_workspace()["project_root"]).resolve()
            sc_res = _ci.scan_project_artifacts(graph, proj, max_commits=args.max_commits, include_fingerprints=bool(args.include_fingerprints))
            _emit({"ok": True, "graph_root": str(gdir), **sc_res})
        elif args.cmd == "ingest-obelisk":
            if args.sessions_json is not None:
                dec = json.loads(args.sessions_json)
            else:
                if (sp := args.source_file or (Path(args.source) if args.source else None)) is None:
                    return _fail("CLI_USAGE_ERROR", "ingest-obelisk requires <source>, --file, or --sessions-json")
                raw_t = sp.expanduser().resolve().read_text(encoding="utf-8-sig").strip()
                try:
                    dec = json.loads(raw_t) if raw_t.startswith(("[", "{")) else [json.loads(ln) for ln in raw_t.split("\n") if ln.strip()]
                except json.JSONDecodeError:
                    dec = [json.loads(ln) for ln in raw_t.split("\n") if ln.strip()]
            _emit({"ok": True, "graph_root": str(gdir), **_ci.ingest_obelisk_sessions(graph, dec if isinstance(dec, list) else ([dec] if isinstance(dec, dict) else []))})
        elif args.cmd == "challenge":
            items = _cl.generate_challenge_prompts(graph, snapshot=snap)
            _emit({"ok": True, "graph_root": str(gdir), "snapshot": snap, "count": len(items), "challenges": items}, text_cmd=tcmd)
        elif args.cmd == "programme":
            if (pr := args.programme if args.programme is not None else args.programme_opt) is None:
                return _fail("CLI_USAGE_ERROR", "programme requires <programme_node_id> or --node <id>")
            if (pid := _resolve_existing_node_id(graph, pr, snapshot=snap)) is None:
                return _fail("NODE_NOT_FOUND", missing=[pr])
            _emit({"ok": True, **_cl.evaluate_programme_health(graph, pid, snapshot=snap)}, text_cmd=tcmd)
        elif args.cmd == "ingest-math-catalog":
            _emit({"ok": True, "graph_root": str(gdir), **_can.ingest_math_tool_catalog(graph, Path(args.catalog).expanduser().resolve(), catalog_tag=args.tag)})
        elif args.cmd == "stats":
            if args.assessment is not None:
                if (aid := _resolve_existing_node_id(graph, args.assessment, snapshot=snap)) is None:
                    return _fail("ASSESSMENT_NOT_FOUND", assessment=args.assessment)
                _emit({"ok": True, **_cs.evaluate_statistical_lens(graph, aid, snapshot=snap, alpha=args.alpha, test_index=args.test_index)}, text_cmd=tcmd)
            else:
                _emit({"ok": True, "graph_root": str(gdir), "stats": graph.stats(snapshot=snap), "integrity": graph.verify_integrity()}, text_cmd=tcmd)
        elif args.cmd == "blast":
            if (tr := args.node if args.node is not None else args.node_opt) is None:
                return _fail("CLI_USAGE_ERROR", "blast requires <tainted_node_id> or --node <tainted_node_id>")
            if (tid := _resolve_existing_node_id(graph, tr, snapshot=snap)) is None:
                return _fail("NODE_NOT_FOUND", missing=[tr])
            res = _cl.compute_blast_radius(graph, tid, scope=_parse_json_or_str(args.scope), revision_payload=_parse_json_dict(args.revision, flag="--revision"), snapshot=snap)
            _emit({"ok": True, **res}, text_cmd=tcmd)
        elif args.cmd == "pack":
            if int(args.budget) < 1:
                return _fail("CLI_USAGE_ERROR", "--budget must be >= 1")
            res = _cl.compile_working_context_pack(graph, task=args.task, budget=int(args.budget), snapshot=snap)
            if args.json:
                _emit({"ok": True, "graph_root": str(gdir), "client": args.client, **res})
            elif args.client == "agy":
                print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": res["rendered"]}}]} if res["rendered"] else {}, ensure_ascii=False))
            elif args.client == "claude":
                out_h = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": res["rendered"]}} if res["rendered"] else {}
                print(json.dumps(out_h, ensure_ascii=False))
            else:
                sys.stdout.write(res["rendered"])
        elif args.cmd == "apply":
            sa = str(args.source if args.source is not None else "-")
            if sa == "-":
                raw_t = sys.stdin.read()
            else:
                try:
                    sp = Path(sa).expanduser() if ("\n" not in sa and '"' not in sa) else None
                    raw_t = sp.read_text(encoding="utf-8-sig") if (sp is not None and sp.is_file()) else sa
                except OSError:
                    raw_t = sa
            want_m = bool(args.mirror_global) or _env_truthy("RDS_GRAPH_MIRROR_GLOBAL")
            _emit({"graph_root": str(gdir), **_cline.apply_ctx_lines(graph, raw_t, project=_proj_name(args.project), mirror_global=want_m)})
        elif args.cmd == "export":
            res = _EXPORT_FORMATS[args.format](graph, snapshot=snap)
            overall = str((res.get("manifest") or {}).get("overall") or "")
            if args.out is not None:
                op = args.out.expanduser().resolve()
                op.parent.mkdir(parents=True, exist_ok=True)
                op.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
                _emit({"ok": True, "format": args.format, "out": str(op), "manifest": res.get("manifest")})
            else:
                _emit({"ok": True, "format": args.format, **res})
            return 2 if (args.strict and overall == "BLOCKED") else 0
        elif args.cmd == "audit":
            aids: list[str] | None = None
            if exp_a := bool(args.assessment):
                r_aids, m_aids = [], []
                for a in args.assessment:
                    (r_aids.append(rid) if (rid := _resolve_existing_node_id(graph, a, snapshot=snap)) is not None else m_aids.append(a))
                if m_aids:
                    return _fail("ASSESSMENT_NOT_FOUND", missing=m_aids)
                aids = r_aids
            all_ev, hit, f_ids = _cl.audit_assessments(graph, aids, snapshot=snap, max_set_size=args.max_set_size)
            unlinked, linked = [e for e in all_ev if e["status"] == "UNLINKED_STUB"], [e for e in all_ev if e["status"] != "UNLINKED_STUB"]
            shown = all_ev if (exp_a or args.include_unlinked) else linked
            _emit({
                "ok": True, "graph_root": str(gdir), "snapshot": snap, "assessment_count": len(shown), "linked_assessment_count": len(linked),
                "unlinked_stub_count": len(unlinked), "status_counts": dict(sorted(Counter(e["status"] for e in shown).items())),
                "failed_assessment_ids": f_ids, "hitting_sets": hit, "assessments": shown,
            }, text_cmd=tcmd)
        elif args.cmd == "search":
            hits = [dict(h.to_dict() if hasattr(h, "to_dict") else h) for h in graph.search_fts(args.query, limit=args.limit, snapshot=snap)]
            lbl = _clb.FastLabeler(graph, snapshot=snap)
            lbl.prefetch([str(hd.get("id") or "") for hd in hits])
            ser = [{**hd, "label": (d := lbl.describe(str(hd.get("id") or "")))["label"], "untrusted": d["untrusted"]} for hd in hits]
            _emit({"ok": True, "query": args.query, "count": len(ser), "hits": ser}, text_cmd=tcmd)
        elif args.cmd == "pin":
            _emit({"ok": True, "snapshot": graph.pin_snapshot(label=args.label)})
        elif args.cmd == "verify":
            res = graph.verify_integrity()
            _emit({"ok": bool(res.get("ok")), **res}, text_cmd=tcmd)
            return 0 if res.get("ok") else 1
        elif args.cmd == "rebuild-index":
            _emit({"ok": True, "graph_root": str(gdir), "rebuilt": graph.rebuild_index()})
        return 0
    except (PermissionError, FileNotFoundError, OSError, sqlite3.OperationalError) as exc:
        ro_tok = ("unable to open database file", "readonly", "permission denied")
        if is_ro and (isinstance(exc, (PermissionError, FileNotFoundError)) or any(tok in str(exc).lower() for tok in ro_tok)):
            return _fail("GRAPH_NOT_FOUND", str(exc), graph_root=str(gdir or explicit_g or ""))
        return _fail(str(exc))
    except (ValueError, KeyError, json.JSONDecodeError, sqlite3.DatabaseError, RecursionError) as exc:
        return _fail(str(exc))


def _handoff_graph(root: Path, *, auto_init: bool = False) -> _cg.ContextGraph:
    r = Path(root).expanduser().resolve()
    sub = next((s for s in ("context_graph", "graph") if (r / ".rds" / s / "nodes.jsonl").is_file()), "context_graph")
    return _cg.ContextGraph(r / ".rds" / sub, auto_init=auto_init)


def verify_handoff(root_or_latest: Path, *, branch: str = "", checkpoint_id: str = "", budget: int = 450) -> dict[str, Any]:
    """Verify explicit or latest handoff checkpoint against graph integrity, branch match, and TMS staleness."""
    p = Path(root_or_latest).expanduser().resolve()
    root = p.parents[2] if (p.is_file() and p.name == "latest.json" and p.parent.name == "handoff") else p
    req_br, req_cp = str(branch or "").strip(), str(checkpoint_id or "").strip()
    latest = _fs.read_json_safe(root / ".rds" / "handoff" / "latest.json") or {}
    lat_br = str(latest.get("branch") or "")
    eff_branch = req_br or lat_br or "main"
    cp_id = req_cp or ("" if (req_br and req_br != lat_br) else str(latest.get("checkpoint_id") or ""))
    g = _handoff_graph(root, auto_init=False)
    try:
        integ, loaded = g.verify_integrity(), _cbus.load_checkpoint(g, checkpoint_id=cp_id, branch=eff_branch, budget=budget)
    except (KeyError, ValueError, FileNotFoundError, OSError) as exc:
        return {"ok": False, "status": "FAIL", "error": str(exc), "summary": str(exc)[:120]}
    stale, cp = list(loaded.get("stale_pinned") or ()), loaded["checkpoint"]
    cp_br = str(cp.get("branch") or eff_branch)
    if req_br and cp_br != req_br:
        err = f"CHECKPOINT_BRANCH_MISMATCH:{req_br}!={cp_br}"
        return {"ok": False, "status": "FAIL", "error": err, "checkpoint_id": cp["checkpoint_id"], "branch": cp_br, "summary": err}
    ok = bool(integ.get("ok")) and not stale
    status = "PASS" if ok else ("STALE" if integ.get("ok") else "FAIL")
    return {
        "ok": ok, "status": status, "checkpoint_id": cp["checkpoint_id"], "commit_id": cp["commit_id"], "branch": cp_br,
        "goal": cp["goal"], "stale_pinned": stale, "integrity_ok": bool(integ.get("ok")),
        "summary": f"{status} cp={cp['checkpoint_id'][:12]} stale={len(stale)}", "rendered": loaded["rendered"],
    }


def main_handoff(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `rds handoff <pack|verify|freeze|status>` backed by `ctx_bus` checkpoints."""
    ap = argparse.ArgumentParser(prog="rds handoff", description="Checkpoint-backed handoff pack/verify/freeze/status.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    _A, _P, _E, _T = {"action": "append", "default": []}, {"type": Path, "default": None}, {"default": ""}, {"action": "store_true"}
    pf = (
        ("--root", _P), ("--goal", _E), ("--pinned", _A), ("--frontier", _A), ("--obligations", _A),
        ("--residual", _E), ("--reopen-if", _E), ("--branch", {"default": "main"}), ("--actor", {"default": "agent"}), ("--json", _T),
    )
    vf = (("--root", _P), ("--checkpoint-id", _E), ("--branch", _E), ("--budget", {"type": int, "default": 450}), ("--json", _T))
    for name, flags in (("pack", pf), ("freeze", pf), ("verify", vf), ("status", vf)):
        _add_flags(sub.add_parser(name), flags)
    args = ap.parse_args(argv)
    root = (args.root or Path.cwd()).expanduser().resolve()
    lpath = root / ".rds" / "handoff" / "latest.json"
    if args.cmd in ("pack", "freeze"):
        goal, g = str(args.goal or "").strip() or f"Handoff snapshot for {root.name}", _handoff_graph(root, auto_init=True)
        res = _cbus.save_checkpoint(
            g, goal=goal, pinned_ids=args.pinned, active_frontier_ids=args.frontier, open_obligations=args.obligations,
            residual=args.residual, reopen_if=args.reopen_if, actor_id=args.actor, branch=args.branch,
        )
        snap_id = g.pin_snapshot(label=f"handoff:{args.branch}")["snapshot_id"] if args.cmd == "freeze" else ""
        ptr = {
            "schema": "rds.handoff.v2", "handoff_id": res["checkpoint_id"][:12], "checkpoint_id": res["checkpoint_id"],
            "commit_id": res["commit_id"], "branch": args.branch, "goal": goal, **({"snapshot_id": snap_id} if snap_id else {}),
        }
        _fs.atomic_write_json(lpath, ptr)
        print(json.dumps({"ok": True, "action": args.cmd, **ptr, "rendered": res["rendered"]}, ensure_ascii=False, indent=2) if args.json else res["rendered"])
        return 0
    latest, has_sel = (_fs.read_json_safe(lpath) or {}), bool(args.branch or args.checkpoint_id)
    if args.cmd == "verify" or latest or has_sel:
        res = verify_handoff(root, branch=args.branch, checkpoint_id=args.checkpoint_id, budget=args.budget)
    else:
        res = {"ok": True, "status": "EMPTY", "summary": "No handoff checkpoint recorded."}
    out = res if args.cmd == "verify" else {**res, "latest": latest}
    print(json.dumps(out, ensure_ascii=False, indent=2) if args.json else res["summary"])
    return 0 if (res["ok"] or (args.cmd == "status" and not has_sel)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
