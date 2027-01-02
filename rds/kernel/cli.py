"""Unified zero-friction research cockpit CLI (`rds`)."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

sys.dont_write_bytecode = True

import rds.kernel.cli_ops as _cli_ops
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

Core Workhorses:
  status [dir] [--ai|--json]          10-second Decision Card pulse
  ask / swarm [--fast]                Worker (`rds ask`) or multi-harness swarm (`rds swarm`)
  memory <wake|trace|graph|consolidate|taste|frontier|kb>  Structured Context Graph, TraceKB & memory
  frontier <align|check|scan|add|…>   External frontier brain & anti-reinvention check
  verify [target] [flags]             One-shot deterministic audit (program, PaperBasis, manuscript, PDF, --code)
  review [target] [flags]             Blind review (`--mode review|freeze|outline|reader|code-audit|causal|method-audit|theory-audit`)
  doc <plan|write|rewrite|audit>      Route-B human-readable docs & manuscript publishing
  colab <subcmd>                      Pooled Colab GPU dispatch, watch, and fetch
  solve <consolidate|program|handoff> Task consolidation, research program DAG, & Handoff v2
  ops <subcmd> [args...]              Ops entry (`colab`, `doctor`, `sync`, `quota`, `sim`, `install-cli`, …)

Domain & Publishing Verbs:
  hook <pre-invocation|wake> | entity <list|promote|probe|tombstone> | track <show|intent|close>
  paper | brief | gate | typeset | fig | bib | bilingual | plain | handoff | zero-to-one | program
  taste | kb | session | pin | sim | quota | init | doctor | check | probe-harnesses | sync
"""

OPS_SUBCOMMANDS = frozenset({
    "doc", "zero-to-one", "install-cli", "colab", "quota", "sync", "doctor", "init", "check",
    "kb", "session", "pin", "sim", "handoff", "taste", "program", "probe-harnesses",
    "memory", "solve", "hook", "entity", "track",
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
            if not np.is_file():
                continue
            first_obj: Any = None
            with np.open("r", encoding="utf-8-sig", errors="replace") as fh:
                for raw_ln in fh:
                    if raw_ln.strip():
                        first_obj = json.loads(raw_ln)
                        break
            if not (isinstance(first_obj, dict) and isinstance(first_obj.get("id"), str) and first_obj["id"].strip() and isinstance(first_obj.get("logical_id"), str) and first_obj["logical_id"].strip()):
                continue
            g = cg.ContextGraph(gdir, auto_init=False, read_only=True)
            try:
                st = g.stats()
                if int(st.get("node_count") or 0) <= 0 or g.get_node(first_obj["id"]) is None:
                    continue
                budget = min(450, max(1, int(max_tokens)))
                hdr, ftr = f"[RDS Graph Wake · {root.name}]", "Graph CLI: rds memory graph <pack|apply|run|challenge|analogy|audit|search>"
                pack_budget = max(1, budget - _toks(hdr) - _toks(ftr) - 24)
                pack = cl.compile_working_context_pack(g, task="", budget=pack_budget)
                stat_ln = f"Graph: nodes={st.get('node_count', 0)} edges={st.get('edge_count', 0)} pack_nodes={pack.get('node_count', 0)}"
                body = [hdr, stat_ln] if (_toks(f"{hdr}\n{stat_ln}\n{ftr}") <= budget and len(hdr) + len(stat_ln) + len(ftr) + 2 <= max_chars) else [hdr]
                for cand in [ln for ln in str(pack.get("rendered") or "").splitlines() if ln.strip()]:
                    trial = "\n".join([*body, cand, ftr])
                    if _toks(trial) <= budget and len(trial) <= max_chars:
                        body.append(cand)
                res = "\n".join([*body, ftr])
                return res if (_toks(res) <= budget and len(res) <= max_chars) else (ftr[:max_chars] if _toks(ftr) <= budget else "")
            finally:
                g.close()
        except Exception:
            continue
    return ""


def _find_local_graph_dir(repo_root: Path) -> Path | None:
    base = Path(repo_root).expanduser()
    for sub in ("context_graph", "graph"):
        cand = base / ".rds" / sub
        if (cand / "nodes.jsonl").is_file():
            return cand
    return None


def _exec_env_sha(cwd: Path) -> str:
    raw = f"{sys.version_info[:3]}|{sys.platform}|{Path(cwd).expanduser().resolve()}"
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def _default_ingest_code_diff(**code_diff: Any) -> Any:
    gdir = _find_local_graph_dir(Path(str(code_diff.get("repo_root") or "")))
    if gdir is None:
        return None
    tid, dsha = str(code_diff.get("task_id") or "worker"), str(code_diff.get("diff_sha256") or "")[:12]
    payload = {"kind": "code_diff", **code_diff}
    raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    g = _load_domain("rds.memory.ctx_graph").ContextGraph(gdir, auto_init=False)
    try:
        return g.add_node(
            logical_id=(f"code_diff:{tid}:{dsha}" if dsha else f"code_diff:{tid}"),
            payload=payload, raw_bytes=raw, tags=("code_diff", "rds_ask"),
        )
    finally:
        g.close()


def _default_record_exec_act(
    repo_root: Path, *, op: str, cmd: str = "", code_sha: str = "", inputs: Sequence[str] = (),
    outputs: Sequence[str] = (), exit_code: int = 0, wall_ms: float = 0.0, parent_ids: Sequence[str] = (),
    model: str = "", harness: str = "", metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    gdir = _find_local_graph_dir(repo_root)
    if gdir is None:
        return {"ok": False, "skipped": "no_local_graph"}
    g = _load_domain("rds.memory.ctx_graph").ContextGraph(gdir, auto_init=False)
    try:
        proj = Path(repo_root).expanduser().resolve().name or "global"
        op_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", str(op or "exec")).strip("_")[:32] or "exec"
        valid_parents = [str(p) for p in dict.fromkeys(parent_ids) if p and g.get_node(str(p)) is not None]
        payload: dict[str, Any] = {
            "kind": "act", "schema": "rds.act.v1", "op": str(op or "exec")[:64], "cmd": str(cmd or "")[:240],
            "code_sha": str(code_sha or "")[:40], "env_sha": _exec_env_sha(repo_root),
            "inputs": [str(x)[:160] for x in inputs if str(x)][:16],
            "outputs": [str(x)[:160] for x in outputs if str(x)][:16],
            "exit": int(exit_code), "wall_ms": round(float(wall_ms or 0.0), 2), "parent_ids": valid_parents,
            "model": str(model or "")[:80], "harness": str(harness or "")[:40],
            "status": "pass" if int(exit_code) == 0 else "open", "project": proj,
            "text": f"act({op_slug} rc={int(exit_code)}) {str(cmd or '')[:80]}".strip(),
            **({"metrics": dict(metrics)} if isinstance(metrics, dict) and metrics else {}),
        }
        dig = hashlib.sha256(f"{code_sha}:{cmd}:{exit_code}:{time.time_ns()}".encode("utf-8")).hexdigest()[:12]
        wired = 0
        with g.batch():
            nd = g.add_node(
                logical_id=f"act:{proj}:{op_slug}:{dig}", payload=payload,
                tags=("act", "exec_trace", f"op:{op_slug}", f"project:{proj}"),
            )
            for pid in valid_parents:
                g.add_edge(nd.id, pid, "used", role="depends_on")
                wired += 1
        return {"ok": True, "act_id": nd.id, "graph_root": str(gdir), "edges_wired": wired}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}:{exc}"}
    finally:
        g.close()


def _default_on_verify_outcome(
    repo_root: Path, *, task_id: str, verify_cmd: str, verify_ok: bool, verify_tail: str = "",
) -> dict[str, Any]:
    if os.environ.get("RDS_DISABLE_AUTO_STRIKE", "").strip().lower() in ("1", "true", "yes"):
        return {}
    cmd_clean = str(verify_cmd or "").strip()
    if not cmd_clean:
        return {}
    root = Path(repo_root).expanduser().resolve()
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", str(task_id or "task")).strip("_")[:32] or "task"
    bid = f"{slug}:{hashlib.sha256(cmd_clean.encode('utf-8')).hexdigest()[:8]}"
    try:
        disc = _load_domain("rds.solve.discipline")
        if not verify_ok:
            strike = disc.record_attempt(
                root, bottleneck_id=bid, attempt_kind="local_patch", resolved=False,
                summary=f"verify_failed: {str(verify_tail or '')[:120]}",
            )
            diff_txt = disc.collect_repo_diff(root)
            crutches = disc.scan_diff_crutches(diff_txt)
            out: dict[str, Any] = {"bottleneck_id": bid, "strike": strike, "crutches": crutches}
            if strike.get("locked_out"):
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
        gp = subprocess.run(
            ["git", "-C", str(workdir), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5, shell=False, check=False, **win_kw,
        )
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
        reply_txt = reply_txt + "\n```ctx\n" + "\n".join(str(x) for x in extra_ctx if str(x).strip()) + "\n```"
    if reply_txt.strip():
        out["ctx_capture"] = _default_capture_ctx_fences(project_root, reply_txt, apply=(bool(res.get("ok")) and write_enabled))
    return out


def _default_capture_ctx_fences(repo_root: Path, reply_text: str, *, apply: bool = False) -> dict[str, Any]:
    cln = _load_domain("rds.memory.ctx_line")
    blocks = cln.extract_ctx_fences(reply_text)
    if not blocks or not apply:
        return {"proposals": blocks, "captured": [], "errors": []}
    gdir = _find_local_graph_dir(repo_root)
    if gdir is not None:
        try:
            parsed_blocks = [(b, cln.parse_ctx_lines(b)) for b in blocks]
            safe_blocks = [
                b for b, items in parsed_blocks
                if items and all(not it["supports"] and not it["refutes"] and it["status"] not in ("pass", "refuted") for it in items)
            ]
            if not safe_blocks:
                return {"proposals": blocks, "captured": [], "errors": []}
            g = _load_domain("rds.memory.ctx_graph").ContextGraph(gdir, auto_init=False)
            try:
                return {"proposals": blocks, "captured": [cln.apply_ctx_lines(g, "\n".join(safe_blocks), project=Path(repo_root).name)], "errors": []}
            finally:
                g.close()
        except Exception as exc:
            return {"proposals": blocks, "captured": [], "errors": [f"{type(exc).__name__}:{exc}"]}
    return {"proposals": blocks, "captured": [], "errors": []}


def _default_build_worker_ctx_hint(repo_root: Path, task_query: str = "") -> str:
    gdir = _find_local_graph_dir(repo_root)
    if gdir is not None:
        g = _load_domain("rds.memory.ctx_graph").ContextGraph(gdir, auto_init=False, read_only=True)
        try:
            pk = _load_domain("rds.memory.ctx_lenses").compile_working_context_pack(g, task=task_query[:120], budget=180)
            if body := str(pk.get("rendered") or "").strip():
                return f"Context graph (`rds.ctx_line.v1`; optionally emit a ```ctx block referencing @<id8> handles):\n{body}"
        finally:
            g.close()
    return ""


def ensure_hooks_registered() -> None:
    """Idempotently register all cross-layer composition-root hooks on `DEFAULT_REGISTRAR`."""
    reg = _state.DEFAULT_REGISTRAR
    hooks = (
        ("audit_human_document", lambda *a, **kw: _load_domain("rds.doc.audit_prose").audit_human_document(*a, **kw)),
        ("is_auditable_human_relpath", lambda *a, **kw: _load_domain("rds.doc.audit_prose").is_auditable_human_relpath(*a, **kw)),
        ("tracekb_worker_runner", _default_tracekb_worker_runner),
        ("dispatch_worker", lambda *a, **kw: _load_domain("rds.compute.dispatch").dispatch_worker(*a, **kw)),
        ("dispatch_cmd_ask", lambda *a, **kw: importlib.import_module("rds.compute.dispatch").cmd_ask(*a, **kw)),
        ("issue_artifact_receipt", lambda *a, **kw: _load_domain("rds.doc.paper_basis").issue_artifact_receipt(*a, **kw)),
        ("call_reviewer_json", lambda *a, **kw: _load_domain("rds.doc.review_core").call_reviewer_json(*a, **kw)),
        ("scan_upstream_drift", lambda *a, **kw: _load_domain("rds.solve.audit").scan_upstream_drift(*a, **kw)),
        ("ingest_code_diff", _default_ingest_code_diff),
        ("record_exec_act", _default_record_exec_act),
        ("on_verify_outcome", _default_on_verify_outcome),
        ("on_swarm_turn_complete", _default_on_swarm_turn_complete),
        ("capture_ctx_fences", _default_capture_ctx_fences),
        ("build_worker_ctx_hint", _default_build_worker_ctx_hint),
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


def _cmd_review(rest: list[str]) -> int:
    return _cli_ops.cmd_review(sys.modules[__name__], rest)


def _cmd_gate(rest: list[str]) -> int:
    if _is_help(rest):
        return _run_argv_main(_load_domain("rds.doc.gate"), "rds gate", ["--help"])
    target, flags = _pop_target(rest)
    pdir, _ = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else pdir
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
        print("Usage: rds sync [--install-hooks [--client all|agy|claude|codex|pi] [--dry-run] [--json]]")
        return 0
    if rest and ("--install-hooks" in rest or rest[0] in ("install-hooks", "status", "link", "hook", "pre-sync", "auto-upgrade", "sync-copies")):
        return _sync.main(list(rest))
    _sync.auto_upgrade_local_profile()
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
    """Unified memory entrypoint (`wake | trace | graph | consolidate | taste | frontier | kb`)."""
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds memory <wake|trace|graph|consolidate|taste|frontier|kb> [args...]")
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
        return int(getattr(tkb, "main_trace", tkb.main)(tail) or 0)
    if sub == "graph":
        return int(_load_domain("rds.memory.ctx_cli").main(tail) or 0)
    if sub == "consolidate":
        return int(_load_domain("rds.memory.consolidate").main(tail) or 0)
    if sub == "taste":
        return int(_load_domain("rds.memory.taste").main(tail) or 0)
    if sub == "frontier":
        return int(_load_domain("rds.memory.frontier_align").main_frontier(tail) or 0)
    if sub == "kb":
        return _cmd_kb(tail)
    print(f"rds memory: unknown subcommand {sub!r} (expected wake, trace, graph, consolidate, taste, frontier, or kb)", file=sys.stderr)
    return 2


def _cmd_hook(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds hook <pre-invocation|wake|agy|claude|codex|test> [--client agy|claude|codex] [args...]")
        return 0
    return _router.main(rest)


def _cmd_program(rest: list[str]) -> int:
    prog_mod = _load_domain("rds.solve.program")
    ops_mod = _load_domain("rds.solve.program_ops")
    try:
        return int(ops_mod.run_cli(prog_mod, rest) or 0)
    except SystemExit as exc:
        return int(exc.code or 0)


def _cmd_handoff(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds handoff <pack|verify|freeze|status> [args...]")
        return 0
    if rest[0].lower() in ("pack", "verify", "freeze", "status"):
        return int(_load_domain("rds.solve.program_ops").main_handoff(rest) or 0)
    return _cmd_program(rest)


def _cmd_solve(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds solve <consolidate|program|handoff|pain-gauge|strike|adversary|falsify> [args...]")
        return 0
    sub, tail = rest[0].lower(), rest[1:]
    if sub == "consolidate":
        return int(_load_domain("rds.solve.zero_to_one").main(["consolidate", *tail]) or 0)
    if sub == "handoff":
        return _cmd_handoff(tail)
    if sub == "program":
        return _cmd_program(tail)
    if sub in ("pain-gauge", "strike", "adversary", "falsify"):
        return int(_load_domain("rds.solve.discipline").main([sub, *tail]) or 0)
    print(f"rds solve: unknown subcommand {sub!r} (expected consolidate, program, handoff, pain-gauge, strike, adversary, or falsify)", file=sys.stderr)
    return 2


def _cmd_entity(rest: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="rds entity", description="Promotion-Only <=4 active slot registry & tombstones.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("list", "promote", "probe", "tombstone"):
        sp = sub.add_parser(name)
        sp.add_argument("--target", type=Path, default=None)
        sp.add_argument("--json", action="store_true")
        if name == "promote":
            sp.add_argument("--tier", required=True, choices=("champion", "baseline", "challenger"))
            sp.add_argument("--machine-id", required=True); sp.add_argument("--human-name", required=True)
            sp.add_argument("--evidence-ref", required=True); sp.add_argument("--alias", action="append", default=[])
            sp.add_argument("--run-id", default=""); sp.add_argument("--receipt", default="")
        elif name == "probe":
            sp.add_argument("--run-id", required=True); sp.add_argument("--diff", required=True)
            sp.add_argument("--parent-id", default=None); sp.add_argument("--phrase", default="")
            sp.add_argument("--metric-delta", default=""); sp.add_argument("--receipt-ref", default="")
        elif name == "tombstone":
            sp.add_argument("--mechanism-class", required=True); sp.add_argument("--summary", required=True)
            sp.add_argument("--evidence", action="append", default=[])
    try:
        args = ap.parse_args(rest)
    except SystemExit as exc:
        return int(exc.code or 0)
    root = Path(_ws.discover_workspace(args.target)["project_root"])
    try:
        if args.cmd == "list":
            st = _state.load_state(root)
            res: dict[str, Any] = {"ok": True, "project_root": str(root), "slots": st.get("slots") or {"champion": None, "baseline": None, "challengers": []}, "anonymous_probes": st.get("anonymous_probes") or [], "tombstones": st.get("tombstones") or []}
        elif args.cmd == "promote":
            res = _state.promote_slot(root, tier=args.tier, machine_id=args.machine_id, human_name=args.human_name, evidence_ref=args.evidence_ref, promotion_receipt=args.receipt, aliases=args.alias, run_id=args.run_id)
        elif args.cmd == "probe":
            res = {"ok": True, "probe": _state.register_anonymous_probe(root, run_id=args.run_id, parent_id=args.parent_id, config_diff=args.diff, human_delta_phrase=args.phrase, metric_delta=args.metric_delta, receipt_ref=args.receipt_ref)}
        else:
            res = {"ok": True, "tombstone": _state.record_mechanism_tombstone(root, mechanism_class=args.mechanism_class, human_summary=args.summary, evidence_refs=args.evidence)}
    except (ValueError, PermissionError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


def _cmd_track(rest: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="rds track", description="Unified .rds/state.json track & intent triage.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("show", "status", "intent", "close"):
        sp = sub.add_parser(name)
        sp.add_argument("--target", type=Path, default=None)
        sp.add_argument("--json", action="store_true")
        if name == "intent":
            sp.add_argument("--action", required=True, choices=("refine-main", "spawn-side-quest", "read-only-chat", "explicit-switch"))
            sp.add_argument("--title", default=""); sp.add_argument("--objective", default="")
            sp.add_argument("--goal-ref", default=""); sp.add_argument("--intent-ref", default="")
            sp.add_argument("--note", default=""); sp.add_argument("--authorized", action="store_true")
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
            res = _state.apply_intent(root, action=args.action, title=args.title, objective=args.objective, goal_ref=args.goal_ref, intent_ref=args.intent_ref, authorized=False, capability=None, note=args.note)
        else:
            res = _state.close_round(root, round_id=args.round_id)
    except (ValueError, PermissionError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


def _cmd_swarm(rest: list[str]) -> int:
    mod = _load_domain("rds.compute.swarm_iface")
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
        "polish_diff": _load_domain("rds.doc.audit_prose"),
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
    "brief": ("domain", "rds.doc.review_readers", "main_brief", (), None),
    "gate": ("fn", _cmd_gate),
    "typeset": ("fn", _cmd_typeset),
    "fig": ("fn", _cmd_fig),
    "bib": ("fn", _cmd_bib),
    "bilingual": ("domain", "rds.doc.cli", "main_bilingual", (), None),
    "plain": ("domain", "rds.doc.cli", "main_plain", (), None),
    "program": ("fn", _cmd_program),
    "taste": ("domain", "rds.memory.taste", "main", (), None),
    "kb": ("fn", _cmd_kb),
    "session": ("kernel", _state, "main_session", (), None),
    "pin": ("kernel", _status, "main_pin", (), None),
    "sim": ("fn", _cmd_sim),
    "handoff": ("fn", _cmd_handoff),
    "colab": ("domain", "extras.ops.colab.cli", "main", (), ["status"]),
    "quota": ("domain", "rds.compute.quota", "main", (), None),
    "init": ("fn", _cmd_init),
    "doctor": ("kernel", _doctor, "main", (), None),
    "check": ("kernel", _routes_check, "main", (), ["--repo-only"]),
    "probe-harnesses": ("domain", "rds.compute.harness", "main", ("probe",), None),
    "sync": ("fn", _cmd_sync),
}

_KERNEL_MODULES = (
    _fs, _ws, _profile, _state, _status, _sync, _router, _routes_check, _setup, _doctor, _cli_ops,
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
    return int(getattr(_load_domain(mod_name), attr)([*prefix, *eff_rest]) or 0)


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
