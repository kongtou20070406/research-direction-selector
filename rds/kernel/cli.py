"""Unified zero-friction research cockpit CLI (`rds`)."""

from __future__ import annotations
import argparse, hashlib, importlib, json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path
from typing import Any, Sequence
sys.dont_write_bytecode = True
import rds.kernel.cli_ops as _cli_ops, rds.kernel.doctor as _doctor, rds.kernel.fs as _fs, rds.kernel.profile as _profile
import rds.kernel.router as _router, rds.kernel.state as _state, rds.kernel.status as _status, rds.kernel.sync as _sync, rds.kernel.workspace as _ws

REPO_ROOT = Path(__file__).resolve().parents[2]
rds_workspace = _ws
USAGE = (
    "Usage: rds <command> [args...]\n\n"
    "Core Workhorses: status | ask | swarm | memory <wake|graph|consolidate|taste|frontier> | frontier\n"
    "      verify | review | doc | plain | bilingual | colab | solve | ops\n"
    "More: hook | entity | track | paper | gate | typeset | fig | bib | handoff | zero-to-one\n"
    "      taste | session | pin | quota | init | doctor | check | probe-harnesses | sync\n"
)
OPS_SUBCOMMANDS = frozenset({
    "doc", "zero-to-one", "install-cli", "colab", "quota", "sync", "doctor", "init", "check",
    "session", "pin", "handoff", "taste", "probe-harnesses", "memory", "solve", "hook", "entity", "track",
})


def _load_domain(mod_name: str) -> Any:
    return importlib.import_module(mod_name)


def _find_local_graph_dir(repo_root: Path) -> Path | None:
    base = Path(repo_root).expanduser()
    return next((c for s in ("context_graph", "graph") if ((c := base / ".rds" / s) / "nodes.jsonl").is_file()), None)


def _exec_env_sha(cwd: Path) -> str:
    raw = f"{sys.version_info[:3]}|{sys.platform}|{Path(cwd).expanduser().resolve()}"
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def _default_build_graph_wake(project_root: Path, *, max_tokens: int = 450, max_chars: int = 1_800) -> str:
    def _toks(s: str) -> int:
        cjk = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
        return cjk + (len(s) - cjk + 3) // 4

    root, cg, cl = Path(project_root).expanduser(), _load_domain("rds.memory.ctx_graph"), _load_domain("rds.memory.ctx_lenses")
    for gdir in (root / ".rds" / "context_graph", root / ".rds" / "graph"):
        try:
            if not (np := gdir / "nodes.jsonl").is_file():
                continue
            with np.open("r", encoding="utf-8-sig", errors="replace") as fh:
                first = next((json.loads(ln) for ln in fh if ln.strip()), None)
            if not (isinstance(first, dict) and str(first.get("id") or "").strip() and str(first.get("logical_id") or "").strip()):
                continue
            g = cg.ContextGraph(gdir, auto_init=False, read_only=True)
            try:
                st = g.stats()
                if int(st.get("node_count") or 0) <= 0 or g.get_node(first["id"]) is None:
                    continue
                bud, hdr, ftr = min(450, max(1, int(max_tokens))), f"[RDS Graph Wake · {root.name}]", "Graph CLI: rds memory graph <pack|apply|run|challenge|analogy|audit|search>"
                pack = cl.compile_working_context_pack(g, task="", budget=max(1, bud - _toks(hdr) - _toks(ftr) - 24))
                sln = f"Graph: nodes={st.get('node_count', 0)} edges={st.get('edge_count', 0)} pack_nodes={pack.get('node_count', 0)}"
                body = [hdr, sln] if (_toks(f"{hdr}\n{sln}\n{ftr}") <= bud and len(hdr) + len(sln) + len(ftr) + 2 <= max_chars) else [hdr]
                for cand in (ln for ln in str(pack.get("rendered") or "").splitlines() if ln.strip()):
                    if _toks(t := "\n".join([*body, cand, ftr])) <= bud and len(t) <= max_chars:
                        body.append(cand)
                res = "\n".join([*body, ftr])
                return res if (_toks(res) <= bud and len(res) <= max_chars) else (ftr[:max_chars] if _toks(ftr) <= bud else "")
            finally:
                g.close()
        except Exception:
            continue
    return ""


def _default_ingest_code_diff(**code_diff: Any) -> Any:
    if (gdir := _find_local_graph_dir(Path(str(code_diff.get("repo_root") or "")))) is None:
        return None
    tid, dsha = str(code_diff.get("task_id") or "worker"), str(code_diff.get("diff_sha256") or "")[:12]
    payload = {"kind": "code_diff", **code_diff}
    raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    g = _load_domain("rds.memory.ctx_graph").ContextGraph(gdir, auto_init=False)
    try:
        return g.add_node(logical_id=(f"code_diff:{tid}:{dsha}" if dsha else f"code_diff:{tid}"), payload=payload, raw_bytes=raw, tags=("code_diff", "rds_ask"))
    finally:
        g.close()


def _default_record_exec_act(
    repo_root: Path, *, op: str, cmd: str = "", code_sha: str = "", inputs: Sequence[str] = (),
    outputs: Sequence[str] = (), exit_code: int = 0, wall_ms: float = 0.0, parent_ids: Sequence[str] = (),
    model: str = "", harness: str = "", metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if (gdir := _find_local_graph_dir(repo_root)) is None:
        return {"ok": False, "skipped": "no_local_graph"}
    g = _load_domain("rds.memory.ctx_graph").ContextGraph(gdir, auto_init=False)
    try:
        proj = Path(repo_root).expanduser().resolve().name or "global"
        op_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", str(op or "exec")).strip("_")[:32] or "exec"
        valid_p = [str(p) for p in dict.fromkeys(parent_ids) if p and g.get_node(str(p)) is not None]
        payload: dict[str, Any] = {
            "kind": "act", "schema": "rds.act.v1", "op": str(op or "exec")[:64], "cmd": str(cmd or "")[:240],
            "code_sha": str(code_sha or "")[:40], "env_sha": _exec_env_sha(repo_root),
            "inputs": [str(x)[:160] for x in inputs if str(x)][:16], "outputs": [str(x)[:160] for x in outputs if str(x)][:16],
            "exit": int(exit_code), "wall_ms": round(float(wall_ms or 0.0), 2), "parent_ids": valid_p,
            "model": str(model or "")[:80], "harness": str(harness or "")[:40],
            "status": "pass" if int(exit_code) == 0 else "open", "project": proj,
            "text": f"act({op_slug} rc={int(exit_code)}) {str(cmd or '')[:80]}".strip(),
            **({"metrics": dict(metrics)} if isinstance(metrics, dict) and metrics else {}),
        }
        dig = hashlib.sha256(f"{code_sha}:{cmd}:{exit_code}:{time.time_ns()}".encode("utf-8")).hexdigest()[:12]
        with g.batch():
            nd = g.add_node(logical_id=f"act:{proj}:{op_slug}:{dig}", payload=payload, tags=("act", "exec_trace", f"op:{op_slug}", f"project:{proj}"))
            for pid in valid_p:
                g.add_edge(nd.id, pid, "used", role="depends_on")
        return {"ok": True, "act_id": nd.id, "graph_root": str(gdir), "edges_wired": len(valid_p)}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}:{exc}"}
    finally:
        g.close()


def _default_on_verify_outcome(repo_root: Path, *, task_id: str, verify_cmd: str, verify_ok: bool, verify_tail: str = "") -> dict[str, Any]:
    if os.environ.get("RDS_DISABLE_AUTO_STRIKE", "").strip().lower() in ("1", "true", "yes") or not (cmd_c := str(verify_cmd or "").strip()):
        return {}
    root = Path(repo_root).expanduser().resolve()
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", str(task_id or "task")).strip("_")[:32] or "task"
    bid = f"{slug}:{hashlib.sha256(cmd_c.encode('utf-8')).hexdigest()[:8]}"
    try:
        disc = _load_domain("rds.solve.discipline")
        if not verify_ok:
            st = disc.record_attempt(root, bottleneck_id=bid, attempt_kind="local_patch", resolved=False, summary=f"verify_failed: {str(verify_tail or '')[:120]}")
            diff_txt = disc.collect_repo_diff(root)
            out: dict[str, Any] = {"bottleneck_id": bid, "strike": st, "crutches": disc.scan_diff_crutches(diff_txt)}
            if st.get("locked_out"):
                out["adversary_packet"] = disc.build_adversary_packet(diff_text=diff_txt, failure_log=verify_tail)
            return out
        lk = disc.check_lockout(root, bid)
        if lk.get("locked_out"):
            return {"bottleneck_id": bid, "strike": lk}
        if int(lk.get("streak") or 0) > 0:
            st = disc.record_attempt(root, bottleneck_id=bid, attempt_kind="local_patch", resolved=True, summary="verify_passed")
            return {"bottleneck_id": bid, "strike": st}
        return {}
    except Exception as exc:
        return {"bottleneck_id": bid, "error": f"{type(exc).__name__}:{exc}"}


def _default_on_swarm_turn_complete(
    *, project_root: Path, workdir: Path, worker: dict[str, Any], res: dict[str, Any],
    ver: dict[str, Any], parsed: dict[str, Any], verify_cmd: str = "", write_enabled: bool = False,
) -> dict[str, Any]:
    out, wname, code_sha = {}, str(worker.get("worker_name") or "worker"), ""
    win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        gp = subprocess.run(["git", "-C", str(workdir), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5, shell=False, check=False, **win_kw)
        code_sha = gp.stdout.strip()[:40] if gp.returncode == 0 else ""
    except OSError:
        pass
    diff_id, changed = "", list(parsed.get("artifact_paths") or [])
    if write_enabled and res.get("ok") and ver.get("status") != "failed" and changed:
        try:
            nd = _default_ingest_code_diff(
                repo_root=str(project_root), task_id=wname, changed_files=changed, commit_sha=code_sha,
                diff_sha256=hashlib.sha256(",".join(sorted(changed)).encode("utf-8")).hexdigest(),
                model=str(res.get("model") or ""), harness=str(res.get("harness") or ""),
                verify_status=str(ver.get("status") or ""), verify_ok=(ver.get("status") == "passed"),
            )
            diff_id = str(getattr(nd, "id", "") or "")
        except Exception as exc:
            out["code_diff_error"] = f"{type(exc).__name__}:{exc}"
    if diff_id:
        out["code_diff_id"] = diff_id
    if verify_cmd and ver.get("status") in ("passed", "failed"):
        v_ok = ver.get("status") == "passed"
        out["exec_act"] = _default_record_exec_act(
            project_root, op="swarm.verify", cmd=verify_cmd, code_sha=code_sha, inputs=changed,
            outputs=[str(worker.get("last_output_path") or "")], exit_code=(0 if v_ok else int(ver.get("returncode") or 1)),
            wall_ms=float(res.get("elapsed_sec") or 0.0) * 1000.0, parent_ids=([diff_id] if diff_id else ()),
            model=str(res.get("model") or ""), harness=str(res.get("harness") or ""),
            metrics=(ver.get("metrics") if isinstance(ver.get("metrics"), dict) else None),
        )
        out["discipline"] = _default_on_verify_outcome(
            workdir, task_id=wname, verify_cmd=verify_cmd, verify_ok=v_ok, verify_tail=str(ver.get("stderr_tail") or ""),
        )
    reply_txt = str(res.get("text") or "")
    if extra_ctx := (parsed.get("ctx_lines") or []):
        reply_txt += "\n```ctx\n" + "\n".join(str(x) for x in extra_ctx if str(x).strip()) + "\n```"
    if reply_txt.strip():
        out["ctx_capture"] = _default_capture_ctx_fences(project_root, reply_txt, apply=(bool(res.get("ok")) and write_enabled))
    return out


def _default_capture_ctx_fences(repo_root: Path, reply_text: str, *, apply: bool = False) -> dict[str, Any]:
    cln = _load_domain("rds.memory.ctx_line")
    blocks = cln.extract_ctx_fences(reply_text)
    if not blocks or not apply or (gdir := _find_local_graph_dir(repo_root)) is None:
        return {"proposals": blocks, "captured": [], "errors": []}
    try:
        safe = [
            b for b in blocks
            if (its := cln.parse_ctx_lines(b)) and all(not i["supports"] and not i["refutes"] and i["status"] not in ("pass", "refuted") for i in its)
        ]
        if not safe:
            return {"proposals": blocks, "captured": [], "errors": []}
        g = _load_domain("rds.memory.ctx_graph").ContextGraph(gdir, auto_init=False)
        try:
            return {"proposals": blocks, "captured": [cln.apply_ctx_lines(g, "\n".join(safe), project=Path(repo_root).name)], "errors": []}
        finally:
            g.close()
    except Exception as exc:
        return {"proposals": blocks, "captured": [], "errors": [f"{type(exc).__name__}:{exc}"]}


def _default_build_worker_ctx_hint(repo_root: Path, task_query: str = "") -> str:
    if (gdir := _find_local_graph_dir(repo_root)) is not None:
        g = _load_domain("rds.memory.ctx_graph").ContextGraph(gdir, auto_init=False, read_only=True)
        try:
            pack = _load_domain("rds.memory.ctx_lenses").compile_working_context_pack(g, task=task_query[:120], budget=180)
            if body := str(pack.get("rendered") or "").strip():
                return f"Context graph (`rds.ctx_line.v1`; optionally emit a ```ctx block referencing @<id8> handles):\n{body}"
        finally:
            g.close()
    return ""


def _lazy(mod_name: str, attr: str) -> Any:
    return lambda *a, **kw: getattr(importlib.import_module(mod_name), attr)(*a, **kw)


def ensure_hooks_registered() -> None:
    reg = _state.DEFAULT_REGISTRAR
    hooks = (
        ("audit_human_document", _lazy("rds.doc.hygiene", "audit_human_document")),
        ("is_auditable_human_relpath", _lazy("rds.doc.hygiene", "is_auditable_human_relpath")),
        ("dispatch_worker", _lazy("rds.compute.dispatch", "dispatch_worker")),
        ("dispatch_cmd_ask", _lazy("rds.compute.dispatch", "cmd_ask")),
        ("issue_artifact_receipt", _lazy("rds.doc.paper_basis", "issue_artifact_receipt")),
        ("call_reviewer_json", _lazy("rds.doc.review", "call_reviewer_json")),
        ("scan_upstream_drift", _lazy("rds.solve.audit", "scan_upstream_drift")),
        ("ingest_code_diff", _default_ingest_code_diff), ("record_exec_act", _default_record_exec_act),
        ("on_verify_outcome", _default_on_verify_outcome), ("on_swarm_turn_complete", _default_on_swarm_turn_complete),
        ("capture_ctx_fences", _default_capture_ctx_fences), ("build_worker_ctx_hint", _default_build_worker_ctx_hint),
        ("build_graph_wake", _default_build_graph_wake),
    )
    for name, fn in hooks:
        if reg.get_hook(name) is None:
            reg.register_hook(name, fn)
    if reg.get_hook("deliverable_gate") is None:
        def _deliv_gate(*a: Any, **kw: Any) -> Any:
            return _load_domain("rds.solve.supervisor").accept_deliverable(*a, doc_auditor=kw.pop("doc_auditor", reg.get_hook("audit_human_document")), **kw)
        reg.register_hook("deliverable_gate", _deliv_gate)


_ensure_default_hooks = ensure_hooks_registered


def _is_help(rest: list[str]) -> bool:
    return any(tok in ("-h", "--help") for tok in rest)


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
    return (Path(rest[0]), rest[1:]) if (rest and not rest[0].startswith("-") and Path(rest[0]).exists()) else (None, list(rest))


def _resolve_paper_dir(target: Path | None) -> tuple[Path, dict]:
    ws = _ws.discover_workspace(target)
    return (Path(ws["paper_dir"]) if ws["paper_dir"] else (target.resolve() if (target and target.is_dir()) else Path(ws["project_root"]))), ws


def _cmd_review(rest: list[str]) -> int:
    return _cli_ops.cmd_review(sys.modules[__name__], rest)


def _cmd_ask(rest: list[str]) -> int:
    return _cli_ops.cmd_ask(sys.modules[__name__], rest)


def _cmd_verify(rest: list[str]) -> int:
    return _cli_ops.cmd_verify(sys.modules[__name__], rest)


def _emit_verify_compact(payload: dict, *, base_dir: Path | None = None, want_json: bool = False) -> None:
    _cli_ops.emit_verify_compact(payload, base_dir=base_dir, want_json=want_json, tempfile_mod=tempfile)


def _cmd_gate(rest: list[str]) -> int:
    if _is_help(rest):
        return _run_argv_main(_load_domain("rds.doc.gate"), "rds gate", ["--help"])
    target, flags = _pop_target(rest)
    pdir, _ = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else pdir
    mode_arg = [] if any(f in flags for f in ("--milestone", "--polish-diff", "--check-bundle")) else ["--milestone"]
    return _run_argv_main(_load_domain("rds.doc.gate"), "rds gate", [str(eff.parent if eff.is_file() else eff), *mode_arg, *flags])


def _cmd_typeset(rest: list[str]) -> int:
    if _is_help(rest):
        return int(_load_domain("rds.doc.cli").main_typeset(["--help"]) or 0)
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else (Path(ws["main_tex"]) if ws["main_tex"] else pdir)
    snap = str(pdir / ".gate_cache" / "prose_snapshot.json")
    fmap = {"--snapshot": ["--snapshot-prose", snap], "--verify": ["--verify-prose", snap], "--render": ["--render-annotated"]}
    return int(_load_domain("rds.doc.cli").main_typeset([str(eff), *(it for tok in flags for it in fmap.get(tok, [tok]))]) or 0)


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
    ws_bib = _resolve_paper_dir(target)[1]["bib"]
    if (bib := target or (Path(ws_bib) if ws_bib else None)) is None:
        print("rds bib: no .bib file found; pass path explicitly.", file=sys.stderr)
        return 2
    norm = [{"--fix-dblp": "--format-dblp"}.get(tok, tok) for tok in flags]
    if "--fix-dblp" in flags and "--out" not in norm:
        norm.extend(["--out", str(bib.with_name(f"{bib.stem}_dblp.bib"))])
    return int(dcli.main_bib([str(bib), *norm]) or 0)


def _cmd_sync(rest: list[str] | None = None) -> int:
    if rest and _is_help(rest):
        print("Usage: rds sync [--install-hooks [--client all|agy|claude|codex|pi] [--dry-run] [--json]]")
        return 0
    if rest and ("--install-hooks" in rest or rest[0] in ("install-hooks", "status", "link", "hook", "pre-sync", "auto-upgrade", "sync-copies")):
        return _sync.main(list(rest))
    _sync.auto_upgrade_local_profile()
    subprocess.run(["magpie", "library", "sync"], check=False) if shutil.which("magpie") else _sync.sync_copies()
    return _sync.main([])


def _help_or(rest: list[str], usage: str, fn: Any) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print(usage)
        return 0
    return int(fn(rest) or 0)


def _cmd_init(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        return _doctor.main_bootstrap(["--help"])
    return _doctor.main_bootstrap(rest if rest[0].startswith("-") else ["--init-project", rest[0], *rest[1:]])


def _cmd_memory(rest: list[str]) -> int:
    def _run(args: list[str]) -> int:
        sub, tail = args[0].lower(), args[1:]
        if sub == "wake":
            try:
                if hasattr(taste := _load_domain("rds.memory.taste"), "main_wake"):
                    return int(taste.main_wake(tail) or 0)
            except Exception:
                pass
            return _router.main(["wake", *tail])
        dom = {
            "graph": ("rds.memory.ctx_cli", "main"), "consolidate": ("rds.memory.consolidate", "main"),
            "taste": ("rds.memory.taste", "main"), "frontier": ("rds.memory.frontier_align", "main_frontier"),
        }
        if sub in dom:
            return int(getattr(_load_domain(dom[sub][0]), dom[sub][1])(tail) or 0)
        print(f"rds memory: unknown subcommand {sub!r} (expected wake, graph, consolidate, taste, or frontier)", file=sys.stderr)
        return 2
    return _help_or(rest, "Usage: rds memory <wake|graph|consolidate|taste|frontier> [args...]", _run)


def _cmd_hook(rest: list[str]) -> int:
    return _help_or(rest, "Usage: rds hook <pre-invocation|wake|agy|claude|codex|test> [--client agy|claude|codex] [args...]", _router.main)


def _cmd_handoff(rest: list[str]) -> int:
    return _help_or(rest, "Usage: rds handoff <pack|verify|freeze|status> [args...]", lambda a: _load_domain("rds.memory.ctx_cli").main_handoff(a))


def _cmd_solve(rest: list[str]) -> int:
    def _run(args: list[str]) -> int:
        sub, tail = args[0].lower(), args[1:]
        if sub == "consolidate":
            return int(_load_domain("rds.solve.zero_to_one").main(["consolidate", *tail]) or 0)
        if sub == "handoff":
            return _cmd_handoff(tail)
        if sub in ("pain-gauge", "strike", "adversary", "falsify"):
            return int(_load_domain("rds.solve.discipline").main([sub, *tail]) or 0)
        print(f"rds solve: unknown subcommand {sub!r}", file=sys.stderr)
        return 2
    return _help_or(rest, "Usage: rds solve <consolidate|handoff|pain-gauge|strike|adversary|falsify> [args...]", _run)


def _run_state_cli(ap: argparse.ArgumentParser, rest: list[str], handler: Any) -> int:
    try:
        args = ap.parse_args(rest)
    except SystemExit as exc:
        return int(exc.code or 0)
    root = Path(_ws.discover_workspace(args.target)["project_root"])
    try:
        res = handler(args, root)
    except (ValueError, PermissionError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


def _mk_subparser(prog: str, desc: str, specs: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...]) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=prog, description=desc)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, reqs, opts in specs:
        sp = sub.add_parser(name)
        sp.add_argument("--target", type=Path, default=None)
        sp.add_argument("--json", action="store_true")
        for fl in reqs:
            sp.add_argument(fl, required=True)
        for fl in opts:
            if fl.startswith("append:"):
                sp.add_argument(fl[7:], action="append", default=[])
            elif fl.startswith("flag:"):
                sp.add_argument(fl[5:], action="store_true")
            elif fl.startswith("int:"):
                sp.add_argument(fl[4:], type=int, default=None)
            elif fl.startswith("none:"):
                sp.add_argument(fl[5:], default=None)
            else:
                sp.add_argument(fl, default="")
    return ap


def _cmd_entity(rest: list[str]) -> int:
    ap = _mk_subparser("rds entity", "Active slot registry & tombstones.", (
        ("list", (), ()),
        ("promote", ("--tier", "--machine-id", "--human-name", "--evidence-ref"), ("append:--alias", "--run-id", "--receipt")),
        ("probe", ("--run-id", "--diff"), ("none:--parent-id", "--phrase", "--metric-delta", "--receipt-ref")),
        ("tombstone", ("--mechanism-class", "--summary"), ("append:--evidence",)),
    ))

    def _exec(a: Any, root: Path) -> dict[str, Any]:
        if a.cmd == "list":
            st = _state.load_state(root)
            sl = st.get("slots") or {"champion": None, "baseline": None, "challengers": []}
            return {"ok": True, "project_root": str(root), "slots": sl, "anonymous_probes": st.get("anonymous_probes") or [], "tombstones": st.get("tombstones") or []}
        if a.cmd == "promote":
            return _state.promote_slot(
                root, tier=a.tier, machine_id=a.machine_id, human_name=a.human_name,
                evidence_ref=a.evidence_ref, promotion_receipt=a.receipt, aliases=a.alias, run_id=a.run_id,
            )
        if a.cmd == "probe":
            pr = _state.register_anonymous_probe(
                root, run_id=a.run_id, parent_id=a.parent_id, config_diff=a.diff,
                human_delta_phrase=a.phrase, metric_delta=a.metric_delta, receipt_ref=a.receipt_ref,
            )
            return {"ok": True, "probe": pr}
        tb = _state.record_mechanism_tombstone(root, mechanism_class=a.mechanism_class, human_summary=a.summary, evidence_refs=a.evidence)
        return {"ok": True, "tombstone": tb}

    return _run_state_cli(ap, rest, _exec)


def _cmd_track(rest: list[str]) -> int:
    ap = _mk_subparser("rds track", "Unified .rds/state.json track & intent triage.", (
        ("show", (), ()), ("status", (), ()),
        ("intent", ("--action",), ("--title", "--objective", "--goal-ref", "--intent-ref", "--note", "flag:--authorized")),
        ("close", (), ("int:--round-id",)),
    ))

    def _exec(a: Any, root: Path) -> dict[str, Any]:
        if a.cmd in ("show", "status"):
            return _state.load_state(root)
        if a.cmd == "intent":
            return _state.apply_intent(
                root, action=a.action, title=a.title, objective=a.objective,
                goal_ref=a.goal_ref, intent_ref=a.intent_ref, authorized=False, capability=None, note=a.note,
            )
        return _state.close_round(root, round_id=a.round_id)

    return _run_state_cli(ap, rest, _exec)


def _cmd_check(rest: list[str]) -> int:
    helper = REPO_ROOT / "tests" / "helpers" / "routes_check.py"
    import importlib.util  # noqa: PLC0415
    spec = importlib.util.spec_from_file_location("_rds_routes_check", helper) if helper.is_file() else None
    if spec is None or spec.loader is None:
        print(f"rds check unavailable: missing {helper}", file=sys.stderr)
        return 2
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return int(mod.main(list(rest)) or 0)


def _cmd_ops(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds ops <subcmd> [args...]\n  Subcommands: " + ", ".join(sorted(OPS_SUBCOMMANDS)))
        return 0
    sub, tail = rest[0].lower(), rest[1:]
    if sub == "install-cli":
        res = _doctor.install_global_cli_shim()
        print(f"RDS CLI SHIM: {res['shim_path']} ({res['hint']})")
        return 0 if res.get("ok") else 1
    if sub in OPS_SUBCOMMANDS and sub in _ROUTES:
        return _dispatch(sub, tail)
    print(f"rds ops: unknown subcommand {sub!r}", file=sys.stderr)
    return 2


_ROUTES: dict[str, tuple] = {
    "status": ("kernel", _status, "main", (), None), "memory": ("fn", _cmd_memory), "hook": ("fn", _cmd_hook),
    "solve": ("fn", _cmd_solve), "entity": ("fn", _cmd_entity), "track": ("fn", _cmd_track),
    "doc": ("domain", "rds.doc.cli", "main_doc", (), None), "zero-to-one": ("domain", "rds.solve.zero_to_one", "main", (), None),
    "paper": ("domain", "rds.doc.cli", "main_paper", (), None), "frontier": ("domain", "rds.memory.frontier_align", "main_frontier", (), None),
    "ask": ("fn", _cmd_ask), "swarm": ("domain", "rds.compute.swarm_iface", "main", (), None),
    "verify": ("fn", _cmd_verify), "review": ("fn", _cmd_review), "ops": ("fn", _cmd_ops),
    "gate": ("fn", _cmd_gate), "typeset": ("fn", _cmd_typeset), "fig": ("fn", _cmd_fig), "bib": ("fn", _cmd_bib),
    "bilingual": ("domain", "rds.doc.cli", "main_bilingual", (), None), "plain": ("domain", "rds.doc.cli", "main_plain", (), None),
    "taste": ("domain", "rds.memory.taste", "main", (), None), "session": ("kernel", _state, "main_session", (), None),
    "pin": ("kernel", _status, "main_pin", (), None), "handoff": ("fn", _cmd_handoff),
    "colab": ("domain", "extras.ops.colab.cli", "main", (), ["status"]), "quota": ("domain", "rds.compute.quota", "main", (), None),
    "init": ("fn", _cmd_init), "doctor": ("kernel", _doctor, "main", (), None), "check": ("fn", _cmd_check),
    "probe-harnesses": ("domain", "rds.compute.harness", "main", ("probe",), None), "sync": ("fn", _cmd_sync),
}
_KERNEL_MODULES = (_fs, _ws, _profile, _state, _status, _sync, _router, _doctor, _cli_ops)


def _dispatch(cmd: str, rest: list[str]) -> int:
    _ensure_default_hooks()
    spec = _ROUTES[cmd]
    if spec[0] == "fn":
        return int(spec[1](rest) or 0)
    mod = spec[1] if spec[0] == "kernel" else _load_domain(spec[1])
    return int(getattr(mod, spec[2])([*spec[3], *(rest or spec[4] or [])]) or 0)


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
