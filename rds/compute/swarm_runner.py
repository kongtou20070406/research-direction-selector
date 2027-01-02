"""Detached coroutine supervisor, prompt/context runtime, post-turn SHA guard, and auto-rework runner for RDS Swarm."""

from __future__ import annotations

import argparse, contextlib, datetime as dt, fnmatch, json, math, os, re, subprocess, sys, time
from pathlib import Path
from typing import Any

from rds.compute import exec as _exec, harness as rds_harness, harness_route as _route, metering as _tier, swarm_store as store
from rds.kernel import fs as _fs, profile as _profile, state as _state

sys.dont_write_bytecode = True

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WIN_NO_WINDOW = _fs.WIN_NO_WINDOW
_WIN_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
DEFAULT_FALLBACK_MODEL = "stepthesis/step-5"
READONLY_TOOLS = rds_harness.READONLY_TOOLS
WRITE_TOOLS = rds_harness.WRITE_TOOLS
VALID_CONTEXT_REF_KINDS = ("file", "json_receipt", "patch", "obelisk", "artifact")
_BASH_PS_VAR_RE = re.compile(r'\bbash\s+-[lc]+\s+"[^"]*(?<!\\)\$[A-Za-z_][A-Za-z0-9_]*[^"]*"')
_HIDDEN_CRASH_RE = re.compile(
    r"(?:Traceback\s*\(most\s+recent\s+call\s+last\)|CUDA\s+out\s+of\s+memory|OutOfMemoryError|"
    r"FakeTensorMode|UnsupportedOperatorException|RuntimeError:|AssertionError:|TypeError:)",
    re.I,
)
_CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".hypothesis", ".git"})
_AUTO_PROTECT_DIRS = ("tests", "eval")
_AUTO_PROTECT_PATTERNS = ("test_*.py", "*_test.py", "conftest.py")
run_verifier = _exec.run_local_verifier


def resolve_swarm_model(explicit_model: str = "") -> str:
    """Resolve model in strict priority: explicit -> swarm-worker -> pi-worker -> stepthesis/step-5."""
    if exp := (explicit_model or "").strip():
        return exp
    for role in ("swarm-worker", "pi-worker"):
        cand = (_profile.role_model(role) or "").strip()
        if cand and cand != role and not _profile.is_unmapped_role(cand):
            return cand
    return DEFAULT_FALLBACK_MODEL


def truncate_gist(text: str, *, max_lines: int = 12, max_chars: int = 1600) -> str:
    """Truncate human dashboard preview text (NEVER used as sole inter-agent context)."""
    if not (raw := (text or "").strip()):
        return ""
    lines, trunc = raw.splitlines(), False
    if len(lines) > max_lines:
        lines, trunc = lines[:max_lines], True
    out = "\n".join(lines).strip()
    if len(out) > max_chars:
        out, trunc = out[: max_chars - 14].rstrip(), True
    return f"{out}\n[truncated]" if trunc else out


def sanitize_metrics(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, Any] = {}
    for k, v in list(raw.items())[:24]:
        if not (key := str(k).strip()[:64]):
            continue
        if isinstance(v, bool) or (isinstance(v, (int, float)) and math.isfinite(float(v))):
            clean[key] = v
        elif isinstance(v, str):
            clean[key] = v.strip()[:120]
    return clean


def normalize_context_refs_checked(raw_refs: Any, *, max_items: int = 40) -> dict[str, Any]:
    """Normalize lossless context pointers and report overflow instead of silent truncation."""
    if not raw_refs:
        return {"refs": [], "truncated": False, "dropped_count": 0, "overflow_refs": []}
    all_clean, seen = [], set()
    for item in (raw_refs if isinstance(raw_refs, (list, tuple)) else [raw_refs]):
        rec: dict[str, str] = {}
        if isinstance(item, str) and (s := item.strip()):
            low = s.lower()
            rec = {"kind": "obelisk", "query": s.split(":", 1)[1].strip()[:300]} if low.startswith("obelisk:") else {
                "kind": ("patch" if low.endswith(".patch") else ("json_receipt" if low.endswith(".json") else "file")), "path": s[:400],
            }
        elif isinstance(item, dict):
            path, query = str(item.get("path") or "").strip()[:400], str(item.get("query") or "").strip()[:300]
            lines, note = str(item.get("lines") or "").strip()[:40], str(item.get("note") or "").strip()[:200]
            low_p = path.lower()
            default_kind = "obelisk" if query else ("patch" if low_p.endswith(".patch") else ("json_receipt" if low_p.endswith(".json") else "file"))
            kind = str(item.get("kind") or "").strip().lower() or default_kind
            kind = kind if kind in VALID_CONTEXT_REF_KINDS else "artifact"
            if kind == "obelisk" and not query and path:
                query, path = path[:300], ""
            if path or query:
                rec = {"kind": kind, **{k: v for k, v in (("path", path), ("query", query), ("lines", lines), ("note", note)) if v}}
        if rec and (sig := (rec.get("kind", ""), rec.get("path", ""), rec.get("query", ""), rec.get("lines", ""))) not in seen:
            seen.add(sig)
            all_clean.append(rec)
    cap = max(1, int(max_items))
    return {"refs": all_clean[:cap], "truncated": len(all_clean) > cap, "dropped_count": max(0, len(all_clean) - cap), "overflow_refs": all_clean[cap:]}


def normalize_context_refs(raw_refs: Any, *, max_items: int = 40) -> list[dict[str, str]]:
    return normalize_context_refs_checked(raw_refs, max_items=max_items)["refs"]


def merge_context_refs(existing: Any, incoming: Any, *, max_items: int = 40, overflow_index_path: Path | None = None) -> list[dict[str, str]]:
    """Merge refs losslessly; if total exceeds `max_items`, persist full list to `overflow_index_path` with pointer."""
    raw = [*normalize_context_refs_checked(existing, max_items=10_000)["refs"], *normalize_context_refs_checked(incoming, max_items=10_000)["refs"]]
    chk = normalize_context_refs_checked(raw, max_items=max_items)
    if not chk["truncated"]:
        return chk["refs"]
    kept = list(chk["refs"])
    if overflow_index_path is not None:
        full_refs = [*kept, *chk["overflow_refs"]]
        with contextlib.suppress(OSError):
            _fs.atomic_write_json(overflow_index_path, {"total": len(full_refs), "refs": full_refs}, indent=2)
            ov_note = f"lossless overflow index ({chk['dropped_count'] + 1} additional context_refs)"
            kept = kept[: max(1, max_items - 1)] + [{"kind": "json_receipt", "path": str(overflow_index_path), "note": ov_note}]
    return kept


def collect_parent_context_refs(
    parent_rows: list[dict[str, Any]], patches: list[str] = (), extra_refs: Any = (),
    *, max_items: int = 40, overflow_index_path: Path | None = None,
) -> list[dict[str, str]]:
    """Collect all parent context_refs, raw receipts, artifacts, patches, and explicit refs without silent loss."""
    combined: list[Any] = []
    for p in parent_rows:
        pname = str(p.get("worker_name") or "parent")
        combined.extend(store._loads_json(p.get("context_refs_json"), []))
        if p.get("last_output_path"):
            combined.append({"kind": "json_receipt", "path": str(p["last_output_path"]), "note": f"parent `{pname}` raw receipt"})
        combined.extend({"kind": "artifact", "path": str(ap), "note": f"parent `{pname}` artifact"} for ap in store._loads_json(p.get("artifact_paths"), []))
    combined.extend({"kind": "patch", "path": str(pp), "note": "staged parent git diff patch"} for pp in patches)
    return merge_context_refs(combined, extra_refs or [], max_items=max_items, overflow_index_path=overflow_index_path)


def _get_kernel_hook(name: str):
    if (hook := _state.DEFAULT_REGISTRAR.get_hook(name)) is None:
        with contextlib.suppress(Exception):
            from rds.kernel.cli import ensure_hooks_registered  # noqa: PLC0415
            ensure_hooks_registered()
        hook = _state.DEFAULT_REGISTRAR.get_hook(name)
    return hook if callable(hook) else None


def parse_worker_protocol(text: str, parsed_json: dict[str, Any] | None) -> dict[str, Any]:
    """Parse structured worker output (`gist`, `artifact_paths`, `context_refs`, `mentions`, `metrics`, `ctx_lines`)."""
    obj = parsed_json if isinstance(parsed_json, dict) else {}
    raw_arts, raw_ments, raw_ctx = obj.get("artifact_paths"), obj.get("mentions"), obj.get("ctx_lines")
    art_seq = [raw_arts] if isinstance(raw_arts, str) else (raw_arts if isinstance(raw_arts, (list, tuple)) else [])
    ment_seq = [raw_ments] if isinstance(raw_ments, str) else (raw_ments if isinstance(raw_ments, (list, tuple)) else [])
    ctx_seq = [raw_ctx] if isinstance(raw_ctx, str) else (raw_ctx if isinstance(raw_ctx, (list, tuple)) else [])
    return {
        "gist": truncate_gist(str(obj.get("gist") or text or "").strip()),
        "artifact_paths": [str(p).strip() for p in art_seq if isinstance(p, str) and str(p).strip()][:20],
        "context_refs": normalize_context_refs(obj.get("context_refs")),
        "mentions": [str(m).strip().lstrip("@") for m in ment_seq if isinstance(m, str) and str(m).strip()][:12],
        "metrics": sanitize_metrics(obj.get("metrics")),
        "ctx_lines": [str(c).strip() for c in ctx_seq if isinstance(c, str) and str(c).strip()][:16],
    }


def kill_process_tree(child_pid: int | None, supervisor_pid: int | None, *, runner=None, pid_alive_fn=None) -> tuple[list[int], list[int]]:
    """Terminate worker child process tree first, then supervisor; return `(attempted_pids, still_alive_pids)`."""
    attempted = list(dict.fromkeys(p for p in (child_pid, supervisor_pid) if isinstance(p, int) and p > 0))
    for pid in attempted:
        runner(pid) if runner is not None else _fs.kill_pid_tree(pid, sigkill_only=False, wait_sigterm=0.2, timeout=10.0)
    if pid_alive_fn is not None:
        return attempted, [pid for pid in attempted if pid_alive_fn(pid)]
    return attempted, ([] if runner is not None else [pid for pid in attempted if _fs.pid_alive(pid)])


def _format_context_ref_line(ref: dict[str, str], project_root: str) -> str:
    kind, note = ref.get("kind", "file"), (f" — {ref['note']}" if ref.get("note") else "")
    if kind == "obelisk":
        q = ref.get("query", "")
        return f'- [obelisk] query="{q}" -> run `rds recall "{q}" --project "{project_root}" --no-refresh --ai`{note}'
    return f"- [{kind}] {ref.get('path', '')}{(':' + ref['lines']) if ref.get('lines') else ''}{note}"


def _format_tombstone_line(t: dict[str, Any]) -> str:
    rule = "DO NOT RETRY" if t.get("do_not_retry", True) else "ONLY RETRY WITH NEW DISCRIMINATING EVIDENCE"
    return f"- [tombstone#{t['id']}] branch={t['branch']} | {rule} | reason={t['reason']} | evidence={t['evidence']}"


def _collect_worker_refs(worker: dict[str, Any], parent_rows: list[dict[str, Any]], patch_paths: list[str], a2a_messages: list[dict[str, Any]]) -> dict[str, Any]:
    raw_refs: list[Any] = list(store._loads_json(worker.get("context_refs_json"), []))
    for p in parent_rows:
        if p.get("last_output_path"):
            raw_refs.append({"kind": "json_receipt", "path": str(p["last_output_path"]), "note": f"raw receipt from parent `{p['worker_name']}`"})
        raw_refs.extend({"kind": "artifact", "path": str(ap), "note": f"artifact from `{p['worker_name']}`"} for ap in store._loads_json(p.get("artifact_paths"), []))
        raw_refs.extend(store._loads_json(p.get("context_refs_json"), []))
    raw_refs.extend({"kind": "patch", "path": str(pp), "note": "staged parent git diff patch"} for pp in patch_paths)
    for am in a2a_messages:
        raw_refs.extend(store._loads_json(am.get("context_refs_json"), []))
    return normalize_context_refs_checked(raw_refs)


def _append_shared_prompt_sections(
    parts: list[str], *, project_root: str, compacted_transcript: str, tombstones: list[dict[str, Any]],
    ref_chk: dict[str, Any], a2a_messages: list[dict[str, Any]], pending_mentions: list[str], frontier: bool,
) -> None:
    if compacted_transcript:
        parts.append(f"## Retained Pruned Transcript\n{compacted_transcript}")
    if tombstones:
        title = "## Tombstones (Mandatory Branch Constraints)" if frontier else "## Pruned Branch Tombstones (MANDATORY CONSTRAINTS)"
        parts.append("\n".join([title, *(_format_tombstone_line(t) for t in tombstones)]))
    if norm_refs := ref_chk["refs"]:
        title = "## Primary Context Pointers" if frontier else "## Lossless Context References (Read Primary Sources Directly)"
        lines = [title, *(_format_context_ref_line(r, project_root) for r in norm_refs)]
        if ref_chk["truncated"]:
            lines.append(f"- [overflow] {ref_chk['dropped_count']} extra refs stored in receipt index JSON above.")
        if not frontier:
            lines.append(f'- [code-as-query] Historical recall if needed: `rds recall "<query>" --project "{project_root}" --no-refresh --ai`')
        parts.append("\n".join(lines))
    if a2a_messages or pending_mentions:
        title, pfx = ("## Messages", "from") if frontier else ("## Direct A2A & Follow-Up Instructions", "A2A from")
        m_lines = [*(f"- [{pfx} `{am['from_worker']}`] {am['message']}" for am in a2a_messages), *(f"- {m}" for m in pending_mentions)]
        parts.append("\n".join([title, *m_lines]))


def build_worker_prompt(
    *, swarm: dict[str, Any], worker: dict[str, Any], parent_rows: list[dict[str, Any]],
    tombstones: list[dict[str, Any]], pending_mentions: list[str], patch_paths: list[str] = (),
    a2a_messages: list[dict[str, Any]] = (), usage_meter_line: str = "",
    transcript_path: str = "", compacted_transcript: str = "", taste_block: str = "",
) -> str:
    """Assemble tier-asymmetric coroutine prompt (`frontier` minimal-scaffold vs `worker` structured guardrails)."""
    parts, project_root = [], str(swarm["project_root"])
    eff_model = str(worker.get("model") or swarm.get("default_model") or "").strip()
    frontier = _tier.classify_model_tier(eff_model) == "frontier"
    depth, max_depth = int(worker.get("depth") or 1), int(worker.get("max_depth") or swarm.get("default_max_depth") or 3)
    budget, used = int(worker.get("token_budget") or 0), int(worker.get("tokens_used") or 0)
    harness, parent_call = str(worker.get("harness") or swarm.get("default_harness") or "pi"), worker.get("parent_call_id") or "root"
    verify_cmd = str(worker.get("verify_cmd") or swarm.get("verify_cmd") or "").strip()
    eff_ir = str(worker.get("ir_contract") or swarm.get("ir_contract") or "").strip()
    owned_paths = store.normalize_write_scopes(store._loads_json(worker.get("owned_paths_json"), []))
    meter_s = usage_meter_line or _tier.format_usage_meter_line(
        _tier.compute_usage_meter(eff_model, None, elapsed_sec=float(worker.get("elapsed_sec") or 0.0), token_budget=budget, cumulative_tokens=used)
    )
    ref_chk = _collect_worker_refs(worker, parent_rows, list(patch_paths), list(a2a_messages))

    if frontier:
        parts.append("\n".join([
            "## Runtime Environment (tier=frontier · minimal-scaffold)",
            f"- Worker: {worker['worker_name']} | swarm={swarm['swarm_id']} | harness={harness} | model={eff_model or 'auto'}",
            f"- Workdir: {worker['workdir']} (mode={worker['workspace_mode']}, depth={depth}/{max_depth}, parent={parent_call})",
            f"- {meter_s}",
            *([f"- Kernel Verifier (must exit 0): `{verify_cmd}`"] if verify_cmd else []),
            *([f"- Canonical IR (`{eff_ir}`) — Anti-Shadow-IR Mandate: conform strictly; never invent parallel shadow IRs."] if eff_ir else []),
            *([f"- Owned Write Scope: `{', '.join(owned_paths)}`"] if owned_paths else []),
            *([f"- Self-Managed Transcript: `{transcript_path}` (prune stale non-immutable `items` in-place; invalid edits auto-revert)."] if transcript_path else []),
            f'- Lock-Free Recall: `rds recall "<query>" --project "{project_root}" --no-refresh --ai`',
        ]))
    else:
        if taste_block.strip():
            parts.append(f"## Active Scientific Taste\n{taste_block.strip()}")
        parts.append(
            f"## Swarm Coroutine Assignment\n- Swarm: {swarm['title']} ({swarm['swarm_id']})\n"
            f"- Worker: {worker['worker_name']} (harness={harness}, wave={worker['wave']}, depth={depth}/{max_depth}, "
            f"parent_call={parent_call}, workspace={worker['workspace_mode']})\n"
            f"- Budget: tokens_used={used}/{budget if budget > 0 else 'unlimited'}\n- {meter_s}\n- Workdir: {worker['workdir']}"
        )
        if eff_ir or owned_paths:
            parts.append("\n".join([
                "## Value-Stream & Canonical IR Contract (Anti-Conway Ownership)",
                *([f"- Canonical IR / Schema Source of Truth: `{eff_ir}`", "- Anti-Shadow-IR Mandate: Conform strictly; never invent parallel shadow IRs."] if eff_ir else []),
                *([f"- Single-Writer Owned Scope (ONLY edit matching paths): `{', '.join(owned_paths)}`"] if owned_paths else []),
            ]))
        parts.append(
            "## Read-Only Analysis & Recall Tools\n"
            "- Read-only mode: NEVER modify repo files; POSIX bash uses `2>/dev/null` (never `2>nul`); Python uses `PYTHONDONTWRITEBYTECODE=1 -B`.\n"
            f'- Recall: `obelisk --search "<query>" --no-refresh --limit 5 --project-path "{project_root}"` '
            f'or `rds recall "<query>" --project "{project_root}" --no-refresh --ai`.'
        )
    if (ctx_fn := _get_kernel_hook("build_worker_ctx_hint")) is not None:
        with contextlib.suppress(Exception):
            if hint := ctx_fn(Path(project_root), str(worker.get("brief") or "")[:120]):
                parts.append(f"## Active Context Graph\n{hint}")
    _append_shared_prompt_sections(
        parts, project_root=project_root, compacted_transcript=compacted_transcript, tombstones=tombstones,
        ref_chk=ref_chk, a2a_messages=list(a2a_messages), pending_mentions=pending_mentions, frontier=frontier,
    )
    if not frontier and parent_rows:
        lines = [
            "## Parent Lineage (Inspect Raw Receipts / Patches / Artifacts Above First)",
            *(
                f"- Parent `{p['worker_name']}` (wave {p['wave']}, depth={p.get('depth', 1)}, verifier={p.get('verifier_status')}):\n"
                f"  raw_receipt: {p.get('last_output_path') or '(none)'}\n  artifacts: {p.get('artifact_paths') or '[]'}\n"
                f"  preview_gist (dashboard only): {(p.get('gist') or '').strip()}"
                for p in parent_rows
            ),
            *(["- Parent diff patches staged at: " + ", ".join(patch_paths)] if patch_paths else []),
        ]
        parts.append("\n".join(lines))
    parts.append(f"## {'Task' if frontier else 'Brief'}\n{worker['brief']}")
    parts.append(
        '## Final Output (JSON object)\n{"gist": "<=12 concise lines", "artifact_paths": ["rel/path"], '
        '"context_refs": [{"kind": "file|json_receipt|patch|obelisk", "path": "path", "lines": "L1-L40"}], "mentions": [], "metrics": {}, "ctx_lines": []}'
        if frontier
        else '## Required Final Output Protocol (JSON only)\nReturn a single JSON object:\n'
             '{"gist": "<=12 lines", "artifact_paths": ["rel/path"], "context_refs": [{"kind": "file|json_receipt|patch|obelisk", "path": "path", "lines": "L1-L40"}], '
             '"mentions": [], "metrics": {}, "ctx_lines": []}'
    )
    return "\n\n".join(parts) + "\n"


def build_resume_prompt(
    *, swarm: dict[str, Any], worker: dict[str, Any], follow_ups: list[str], a2a_messages: list[dict[str, Any]] = (),
    new_context_refs: list[dict[str, str]] = (), tombstones: list[dict[str, Any]] = (), verifier_feedback: dict[str, Any] | None = None,
    usage_meter_line: str = "", transcript_path: str = "", transcript_notice: str = "",
) -> str:
    """Build compact delta prompt for native session `resume` with Usage Meter and transcript feedback."""
    is_fr = _tier.classify_model_tier(str(worker.get("model") or swarm.get("default_model") or "")) == "frontier"
    parts = [
        f"## Coroutine Resume (`{worker['worker_name']}` · swarm={swarm['swarm_id']} · resume#{int(worker.get('resume_count') or 0)})",
        *([usage_meter_line] if usage_meter_line else []),
        *([f"- {transcript_notice}"] if transcript_notice else []),
        *([f"- Self-Managed Transcript: `{transcript_path}` (edit non-immutable `items` to prune stale turns if context grows)."] if (transcript_path and is_fr) else []),
    ]
    if verifier_feedback:
        parts.append(
            f"## Deterministic Verifier Failed — Fix Using Exact Error Below\n- Command: `{verifier_feedback.get('cmd', '')}`\n"
            f"- Return code: {verifier_feedback.get('returncode')}\n- Stderr tail:\n```\n{(verifier_feedback.get('stderr_tail') or '(empty)')[:1600]}\n```\n"
            f"- Stdout tail:\n```\n{(verifier_feedback.get('stdout_tail') or '(empty)')[:1000]}\n```"
        )
    if new_context_refs:
        r_lines = [_format_context_ref_line(r, str(swarm["project_root"])) for r in normalize_context_refs(new_context_refs)]
        parts.append("\n".join(["## New Lossless Context References (Read Directly)", *r_lines]))
    if tombstones:
        parts.append("\n".join(["## Active Pruned Branch Tombstones", *(_format_tombstone_line(t) for t in tombstones)]))
    if a2a_messages or follow_ups:
        m_lines = [*(f"- [A2A from `{am['from_worker']}`] {am['message']}" for am in a2a_messages), *(f"- {m}" for m in follow_ups)]
        parts.append("\n".join(["## Follow-Up / A2A Instructions", *m_lines]))
    parts.append("Return a single JSON object as your final answer with keys `gist`, `artifact_paths`, `context_refs`, `mentions`, and `metrics`.")
    return "\n\n".join(parts) + "\n"


def _is_windows() -> bool: return os.name == "nt"


def spawn_supervisor(*, db_path: Path, swarm_id: str, worker_name: str, launch_id: str, log_path: Path, write_enabled: bool = False) -> int:
    """Spawn detached Python supervisor process invoking `python -m rds.compute.swarm_runner`."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    argv = [
        sys.executable, "-E", "-s", "-X", "utf8", "-B", "-m", "rds.compute.swarm_runner",
        "--db", str(db_path), "--swarm-id", swarm_id, "--worker-name", worker_name, "--launch-id", launch_id,
        *(["--write"] if write_enabled else []),
    ]
    kw: dict[str, Any] = {"cwd": str(_REPO_ROOT), "stdin": subprocess.DEVNULL, "close_fds": True, "shell": False, "env": dict(os.environ, PYTHONDONTWRITEBYTECODE="1")}
    win_breakaway, is_win = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000), _is_windows()
    kw["creationflags" if is_win else "start_new_session"] = (_WIN_NO_WINDOW | _WIN_NEW_GROUP | win_breakaway) if is_win else True
    with log_path.open("a", encoding="utf-8") as log_fh:
        try: proc = subprocess.Popen(argv, stdout=log_fh, stderr=log_fh, **kw)
        except OSError:
            if not is_win or not (int(kw.get("creationflags", 0)) & win_breakaway): raise
            kw["creationflags"] = _WIN_NO_WINDOW | _WIN_NEW_GROUP
            proc = subprocess.Popen(argv, stdout=log_fh, stderr=log_fh, **kw)
    return int(proc.pid)


def _record_worker_event(ws_root: Path, *, exit_code: int, stdout_text: str, stderr_text: str, provider: str, worker_id: str, duration_ms: int, tokens: int) -> None:
    with contextlib.suppress(OSError):
        m = _HIDDEN_CRASH_RE.search(f"{stdout_text}\n{stderr_text}")
        hidden = bool(int(exit_code) == 0 and m is not None)
        ep = Path(ws_root).resolve() / ".rds" / "runtime_events.jsonl"
        ep.parent.mkdir(parents=True, exist_ok=True)
        ev = {
            "ts_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "provider": provider,
            "worker_id": worker_id, "cmd_family": "swarm_worker", "raw_exit_code": int(exit_code),
            "effective_failed": int(exit_code) != 0 or hidden, "hidden_exit0_crash": hidden,
            "crash_signature": m.group(0) if m else "", "duration_ms": int(duration_ms), "agent_tokens": int(tokens),
        }
        with ep.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")


def _safe_sha256(path: Path) -> str:
    try: return _fs.sha256_file(path)
    except OSError: return "__unreadable__"


def _has_git_marker(workdir: Path) -> bool:
    try:
        p = Path(workdir).resolve()
        return any((anc / ".git").exists() for anc in (p, *p.parents))
    except OSError: return False


def _probe_git_dirty(workdir: Path) -> tuple[str, list[str] | None, str]:
    """Probe git dirty files distinguishing 'ok', 'not_git', and 'failed' (never conflate failures with clean)."""
    try:
        in_repo = store.is_git_repo(workdir)
    except (OSError, subprocess.SubprocessError) as exc:
        return ("failed", None, str(exc)[:160])
    if not in_repo:
        if _has_git_marker(workdir):
            return ("failed", None, "git rev-parse failed inside git workspace")
        return ("not_git", None, "")
    try:
        proc = store._run_git(["status", "--porcelain", "-z", "-uall"], workdir)
    except (OSError, subprocess.SubprocessError) as exc:
        return ("failed", None, str(exc)[:160])
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"git status rc={proc.returncode}").strip()[:160]
        return ("failed", None, err)
    out, entries, i = [], (proc.stdout or "").split("\0"), 0
    while i < len(entries):
        if len(ent := entries[i]) >= 4:
            out.append(ent[3:].replace("\\", "/"))
            if ("R" in ent[:2] or "C" in ent[:2]) and i + 1 < len(entries) and entries[i + 1]:
                out.append(entries[i + 1].replace("\\", "/"))
                i += 1
        i += 1
    return ("ok", sorted(set(out)), "")


def _git_changed_relpaths(workdir: Path) -> list[str] | None:
    st, paths, _ = _probe_git_dirty(workdir)
    return paths if st == "ok" else None


def _capture_post_turn_baseline(workdir: Path, *, write_enabled: bool, owned_paths: list[str], explicit_protect: list[str]) -> tuple[dict[str, str], dict[str, str] | None]:
    """Capture pre-turn protected file SHA-256 locks and baseline dirty file digests."""
    workdir, protected = Path(workdir).resolve(), {}
    if not workdir.is_dir():
        return protected, None

    def _add(f: Path, *, skip_owned: bool = False) -> None:
        if f.is_file() and f.suffix != ".pyc" and not any(pt in _CACHE_DIRS for pt in f.parts):
            rel = f.relative_to(workdir).as_posix()
            if not (skip_owned and any(store._scopes_overlap(rel, sc) for sc in owned_paths)):
                protected.setdefault(rel, _safe_sha256(f))

    for raw in explicit_protect:
        p = (workdir / raw.replace("\\", "/").strip("/")).resolve()
        if p.is_relative_to(workdir):
            _add(p) if p.is_file() else ([_add(f) for f in sorted(p.rglob("*"))] if p.is_dir() else None)
    if write_enabled:
        for f in (x for x in sorted(workdir.rglob("*")) if x.is_file()):
            rp = f.relative_to(workdir).parts
            if rp[0] in _AUTO_PROTECT_DIRS or (len(rp) == 1 and any(fnmatch.fnmatchcase(f.name, pat) for pat in _AUTO_PROTECT_PATTERNS)):
                _add(f, skip_owned=True)
    st, changed, err = _probe_git_dirty(workdir)
    if st == "failed":
        return protected, {"__git_probe_error__": err or "git status failed"}
    if st != "ok" or changed is None:
        return protected, None
    return protected, {r: (_safe_sha256(workdir / r) if (workdir / r).is_file() else "__deleted__") for r in changed}


def _verify_post_turn_guard(workdir: Path, *, protected_before: dict[str, str], owned_paths: list[str], baseline_dirty: dict[str, str] | None, write_enabled: bool) -> list[str]:
    """Fail-closed post-turn check verifying protected SHA locks, write-scope boundaries, and read-only immutability."""
    workdir, errors = Path(workdir).resolve(), []
    for rel, sha0 in protected_before.items():
        if not (p := workdir / rel).is_file():
            errors.append(f"PROTECTED_FILE_DELETED: {rel}")
        elif _safe_sha256(p) != sha0:
            errors.append(f"PROTECTED_FILE_MODIFIED: {rel}")
    in_git = _has_git_marker(workdir)
    if not in_git:
        try:
            in_git = store.is_git_repo(workdir)
        except (OSError, subprocess.SubprocessError):
            in_git = True
    need_git = (write_enabled and bool(owned_paths)) or (not write_enabled and (baseline_dirty is not None or in_git))
    if not need_git:
        return errors
    if baseline_dirty is None:
        errors.append("GIT_GUARD_UNVERIFIABLE: baseline git status unavailable")
        return errors
    if "__git_probe_error__" in baseline_dirty:
        errors.append(f"GIT_GUARD_UNVERIFIABLE: baseline git status failed ({baseline_dirty['__git_probe_error__']})")
        return errors
    st, live_list, err = _probe_git_dirty(workdir)
    if st != "ok" or live_list is None:
        errors.append(f"GIT_GUARD_UNVERIFIABLE: post-turn git status failed ({err or st})")
        return errors
    live_set = set(live_list)
    for rel in sorted(live_set | set(baseline_dirty)):
        if rel.startswith(".rds-swarm/"):
            continue
        cur_h = _safe_sha256(workdir / rel) if (workdir / rel).is_file() else "__deleted__"
        if rel not in baseline_dirty or cur_h != baseline_dirty[rel] or rel not in live_set:
            if not write_enabled:
                errors.append(f"READONLY_WRITE_VIOLATION: {rel} mutated by read-only worker")
            elif not any(store._scopes_overlap(rel, sc) for sc in owned_paths):
                errors.append(f"WRITE_SCOPE_VIOLATION: {rel} outside {owned_paths}")
    return errors


def _write_turn_receipt(
    ws_root: Path, *, worker_name: str, turn_idx: int, harness: str, model: str, res: dict[str, Any],
    parsed: dict[str, Any], verifier: dict[str, Any], budget_exceeded: bool = False, overage_tokens: int = 0,
    usage_meter: dict[str, Any] | None = None, usage_meter_line: str = "", transcript_sync: dict[str, Any] | None = None,
) -> str | None:
    try:
        rpath = ws_root / "receipts" / f"{worker_name}_turn{turn_idx}.json"
        _fs.atomic_write_json(rpath, {
            "worker_name": worker_name, "turn": turn_idx, "harness": harness, "model": model,
            "model_tier": (usage_meter or {}).get("model_tier") or _tier.classify_model_tier(model),
            "ok": bool(res.get("ok")), "returncode": res.get("returncode"), "session_id": res.get("session_id"),
            "token_usage": res.get("token_usage") or {}, "tokens_used": int(res.get("tokens_used") or 0),
            "usage_meter": usage_meter or {}, "usage_meter_line": usage_meter_line, "transcript_sync": transcript_sync or {},
            "budget_exceeded": bool(budget_exceeded), "overage_tokens": max(0, int(overage_tokens)),
            "attempts": res.get("attempts") or [], "tool_calls": res.get("tool_calls") or [], "raw_text": res.get("text") or "",
            "parsed_json": res.get("json"), "artifact_paths": parsed.get("artifact_paths") or [],
            "context_refs": parsed.get("context_refs") or [], "metrics": parsed.get("metrics") or {},
            "verifier": verifier, "error": res.get("error"), "stderr": res.get("stderr") or "", "saved_at": time.time(),
        }, indent=2)
        return str(rpath)
    except OSError:
        return None


def _record_turn_meter_and_receipt(
    *, ws_root: Path, worker_name: str, worker: dict[str, Any], tstore: _tier.TranscriptStore,
    pre_sha256: str, prompt: str, user_delta: str, token_budget: int, state: dict[str, Any],
) -> None:
    res, ver, parsed = state["res"], state["ver"], state["parsed"]
    res_m, budget_ex = (res.get("usage_meter") or {}), bool(token_budget > 0 and state["total_tokens"] > token_budget)
    meter = _tier.compute_usage_meter(
        state["actual_model"], res.get("token_usage"),
        elapsed_sec=float(worker.get("elapsed_sec") or 0.0) + state["total_turn_elapsed"],
        token_budget=token_budget, cumulative_tokens=state["total_tokens"], prev_tokens=state["prev_meter_tokens"],
        prev_cost_usd=state["prev_cost_usd"], prev_has_unknown_cost=state["prev_has_unk"],
        precomputed_turn_cost_usd=res_m.get("turn_cost_usd"), precomputed_turn_cost_unknown=bool(res_m.get("turn_cost_unknown")),
        turn=state["turn_idx"], estimated_prompt_chars=len(prompt), estimated_reply_chars=len(res.get("text") or ""),
    )
    state["meter_line"] = _tier.format_usage_meter_line(meter)
    state["prev_cost_usd"], state["prev_has_unk"] = meter.get("cumulative_cost_usd"), bool(meter.get("has_unknown_cost"))
    state["prev_meter_tokens"] = int(meter.get("cumulative_tokens") or state["total_tokens"])
    state["tsync"] = tstore.reconcile_after_turn(
        pre_sha256=pre_sha256, turn=state["turn_idx"], prompt_sent=prompt, assistant_summary=parsed["gist"],
        raw_response=res.get("text") or "", meter=meter, meter_line=state["meter_line"], verifier_status=ver["status"],
        user_delta=user_delta, verifier_error=(ver.get("stderr_tail") or "") if ver["status"] == "failed" else "",
    )
    state["receipt_path"] = _write_turn_receipt(
        ws_root, worker_name=worker_name, turn_idx=state["turn_idx"], harness=state["actual_harness"],
        model=state["actual_model"], res=res, parsed=parsed, verifier=ver, budget_exceeded=budget_ex,
        overage_tokens=(state["total_tokens"] - token_budget) if budget_ex else 0,
        usage_meter=meter, usage_meter_line=state["meter_line"], transcript_sync=state["tsync"],
    )


def _claim_worker_turn(conn, swarm_id: str, worker_name: str, launch_id: str, now: float) -> tuple[int, dict[str, Any] | None]:
    conn.execute("BEGIN IMMEDIATE")
    swarm, worker = store.get_swarm(conn, swarm_id), store.get_worker(conn, swarm_id, worker_name)
    if not swarm or not worker:
        conn.execute("ROLLBACK")
        return 1, None
    if worker["state"] != "waiting" or (launch_id and worker.get("launch_id") != launch_id):
        conn.execute("ROLLBACK")
        return 0, None
    token_budget, prev_tokens = int(worker.get("token_budget") or 0), int(worker.get("tokens_used") or 0)
    gb = store.check_swarm_budget(conn, swarm_id)
    budget_err = (
        f"BUDGET_EXCEEDED ({prev_tokens}/{token_budget})" if (token_budget > 0 and prev_tokens >= token_budget)
        else (f"SWARM_BUDGET_EXCEEDED ({gb['tokens_used']}/{gb['global_token_budget']})" if gb["exceeded"] else "")
    )
    if budget_err:
        conn.execute(
            "UPDATE workers SET state='failed', pid=NULL, child_pid=NULL, error=?, finished_at=?, updated_at=? WHERE swarm_id=? AND worker_name=?",
            (budget_err, now, now, swarm_id, worker_name),
        )
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
        return 1, None
    tombstones = store.list_tombstones(conn, swarm_id, active_only=True)
    parent_rows = [p for nm in store._loads_json(worker.get("parent_workers"), []) if (p := store.get_worker(conn, swarm_id, nm)) is not None]
    pending_mentions = store._loads_json(worker.get("pending_mentions"), [])
    claim_tok = launch_id or f"claim_{worker_name}_{int(now * 1000)}"
    a2a_cands = store.list_a2a_messages(conn, swarm_id, to_worker=worker_name, pending_only=True, unclaimed_only=True, limit=50)
    claimed_ids = set(store.claim_a2a_messages(conn, swarm_id, [int(m["id"]) for m in a2a_cands], claim_id=claim_tok, now=now))
    conn.execute(
        "UPDATE workers SET state='working', pid=?, started_at=?, last_heartbeat_at=?, tombstone_ids=?, pending_mentions='[]', updated_at=? "
        "WHERE swarm_id=? AND worker_name=?",
        (os.getpid(), now, now, json.dumps([int(t["id"]) for t in tombstones]), now, swarm_id, worker_name),
    )
    conn.execute("COMMIT")
    return 0, {
        "swarm": swarm, "worker": worker, "tombstones": tombstones, "parent_rows": parent_rows,
        "pending_mentions": pending_mentions, "claim_tok": claim_tok, "token_budget": token_budget, "prev_tokens": prev_tokens,
        "a2a_pending": [m for m in a2a_cands if int(m["id"]) in claimed_ids],
    }


def _make_turn_callbacks(conn, db_path: Path, swarm_id: str, worker_name: str, launch_id: str, claim_tok: str, pending_mentions: list[str]):
    def _abort(err_label: str) -> tuple[int, str | None]:
        ts_err = time.time()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cur_w = store.get_worker(conn, swarm_id, worker_name)
            store.release_a2a_claims(conn, swarm_id, claim_id=claim_tok)
            if cur_w and (not launch_id or cur_w.get("launch_id") == launch_id) and cur_w["state"] == "working":
                restored = json.dumps([*pending_mentions, *store._loads_json(cur_w.get("pending_mentions"), [])], ensure_ascii=False)
                conn.execute(
                    "UPDATE workers SET state='failed', pid=NULL, child_pid=NULL, error=?, pending_mentions=?, finished_at=?, updated_at=? "
                    "WHERE swarm_id=? AND worker_name=?",
                    (err_label[:240], restored, ts_err, ts_err, swarm_id, worker_name),
                )
                store.bump_revision(conn, swarm_id, now=ts_err)
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        return 1, None

    def _hb(sql: str, params: tuple[Any, ...]) -> None:
        with contextlib.suppress(Exception):
            c2 = store.connect(db_path)
            try:
                c2.execute("BEGIN IMMEDIATE")
                c2.execute(sql, params)
                c2.execute("COMMIT")
            finally:
                c2.close()

    def _on_spawn(child_pid: int) -> None:
        ts = time.time()
        sql = "UPDATE workers SET child_pid=?, last_heartbeat_at=?, updated_at=? WHERE swarm_id=? AND worker_name=? AND launch_id=?"
        _hb(sql, (int(child_pid), ts, ts, swarm_id, worker_name, launch_id))

    def _on_activity(last_line: str) -> None:
        ts, where = time.time(), "WHERE swarm_id=? AND worker_name=? AND launch_id=? AND state='working'"
        if last_line:
            _hb(f"UPDATE workers SET last_heartbeat_at=?, last_line=?, updated_at=? {where}", (ts, last_line[:160], ts, swarm_id, worker_name, launch_id))
        else:
            _hb(f"UPDATE workers SET last_heartbeat_at=?, updated_at=? {where}", (ts, ts, swarm_id, worker_name, launch_id))

    return _abort, _on_spawn, _on_activity


def _resolve_turn_harness(swarm: dict[str, Any], worker: dict[str, Any], *, worker_name: str, eff_write: bool) -> dict[str, Any]:
    req_h = str(worker.get("harness") or swarm.get("default_harness") or "pi").strip().lower()
    eff_m = "" if (m := str(worker.get("model") or "").strip()).lower() == "auto" else m
    cap_tier, fb_chain, fb_pairs = str(worker.get("capability_tier") or "").strip(), [], []
    if req_h == "auto":
        sel = _route.select_harness("auto", role=worker_name, tier=cap_tier, write_enabled=eff_write, model=eff_m)
        eff_h, eff_m, fb_chain, fb_pairs = sel["harness"], sel["model"] or eff_m, list(sel.get("fallback_chain") or []), list(sel.get("fallback_pairs") or [])
    else:
        eff_h, eff_m = req_h, eff_m or _route._default_model_for_harness(req_h, write_enabled=eff_write)
        with contextlib.suppress(Exception):
            sel = _route.select_harness("auto", role=worker_name, tier=cap_tier, write_enabled=eff_write, model=eff_m)
            fb_pairs = [p for p in (sel.get("fallback_pairs") or []) if p[0] != eff_h or p[1] != eff_m]
    raw_fast = worker.get("fast_mode") if worker.get("fast_mode") is not None else swarm.get("default_fast")
    return {
        "harness": eff_h, "model": eff_m, "fallback_chain": fb_chain, "fallback_pairs": fb_pairs, "tier": cap_tier,
        "fast": None if raw_fast is None else bool(int(raw_fast)), "effort": str(worker.get("effort") or swarm.get("default_effort") or "").strip(),
    }


def _run_turn_verification(
    *, res: dict[str, Any], verify_cmd: str, workdir: Path, timeout_sec: int, verifier_fn,
    protected_before: dict[str, str], owned_paths: list[str], baseline_dirty: dict[str, str] | None, eff_write: bool,
) -> dict[str, Any]:
    """Enforce post-turn `--protect` SHA & write-scope guard before and after `verify_cmd`."""
    if guard_errs := _verify_post_turn_guard(workdir, protected_before=protected_before, owned_paths=owned_paths, baseline_dirty=baseline_dirty, write_enabled=eff_write):
        return {"status": "failed", "returncode": 2, "metrics": {}, "stderr_tail": "; ".join(guard_errs)[:1600], "stdout_tail": ""}
    if not (res.get("ok") and verify_cmd):
        return {"status": "skipped", "returncode": None, "metrics": {}, "stderr_tail": "", "stdout_tail": ""}
    if _BASH_PS_VAR_RE.search(verify_cmd):
        return {"status": "failed", "returncode": 2, "metrics": {}, "stderr_tail": "SHELL_UNESCAPED_VAR_IN_BASH_QUOTES: Use single-quoted `bash -lc '...'`.", "stdout_tail": ""}
    ver = (verifier_fn or run_verifier)(verify_cmd, workdir, timeout_sec=min(timeout_sec, 180))
    if post_errs := _verify_post_turn_guard(workdir, protected_before=protected_before, owned_paths=owned_paths, baseline_dirty=baseline_dirty, write_enabled=eff_write):
        ver = {**ver, "status": "failed", "returncode": 2, "stderr_tail": f"{'; '.join(post_errs)}\n{ver.get('stderr_tail') or ''}".strip()[:1600]}
    return ver


def _run_auto_rework_loop(conn, ctx: dict[str, Any], state: dict[str, Any]) -> tuple[str, str] | None:
    """Run bounded auto-rework loop with budget fuse, transcript reseed, live 429 resume failover, and tier escalation."""
    swarm_id, worker_name, swarm, worker = ctx["swarm_id"], ctx["worker_name"], ctx["swarm"], ctx["worker"]
    rework_max = min(10, max(0, int(worker.get("auto_rework_max") or 0)))
    auto_escalate, cur_tier = bool(int(worker.get("auto_escalate") or 0)), str(worker.get("capability_tier") or "")
    token_budget, prev_tokens, verify_cmd, tstore, t_init, base_kw = ctx["token_budget"], ctx["prev_tokens"], ctx["verify_cmd"], ctx["tstore"], ctx["t_init"], ctx["base_kw"]
    if not (state["res"].get("ok") and verify_cmd and state["ver"].get("status") == "failed" and rework_max > 0):
        return None
    while state["ver"].get("status") == "failed" and state["rework_count"] < rework_max:
        if token_budget > 0 and state["total_tokens"] >= token_budget:
            tail = str(state["ver"].get("stderr_tail") or "")[:220]
            return ("TOKEN_BUDGET_EXHAUSTED", f"tokens_used={state['total_tokens']} >= token_budget={token_budget}; rc={state['ver'].get('returncode')} {tail}")
        gb_cap = int(swarm.get("global_token_budget") or 0)
        if gb_cap > 0 and (store.swarm_tokens_used(conn, swarm_id) - prev_tokens + state["total_tokens"]) >= gb_cap:
            return ("SWARM_BUDGET_EXCEEDED", f"swarm tokens reached global_token_budget={gb_cap}; rc={state['ver'].get('returncode')}")
        rw_claim, escalated = tstore.claim_reseed_pending(f"{ctx['claim_tok']}_rw{state['rework_count'] + 1}"), False
        pruned_reseed = rw_claim is not None
        if auto_escalate and (next_t := _route.next_escalation_tier(cur_tier or "bulk-free", consecutive_failures=state["rework_count"] + 1)) and next_t != cur_tier:
            with contextlib.suppress(Exception):
                sel = _route.select_harness("auto", role=worker_name, tier=next_t, write_enabled=bool(base_kw["write_enabled"]))
                state["actual_harness"], state["actual_model"] = sel["harness"], sel["model"] or state["actual_model"]
                state["fallback_pairs"], cur_tier, escalated = list(sel.get("fallback_pairs") or []), next_t, True
        if not state["eff_sid"] and not pruned_reseed and not escalated:
            break
        state["rework_count"] += 1
        state["extra_resumes"] += 1
        rw_worker = dict(ctx["worker_with_model"], model=state["actual_model"], resume_count=int(worker.get("resume_count") or 0) + state["extra_resumes"])
        tsync, pre_rw_sha = state["tsync"], tstore.current_sha256()
        rw_notice = (
            f"[transcript-rollback] invalid edit reverted to last_good: {tsync['rollback_error']}" if tsync.get("rolled_back")
            else (f"[transcript-pruned] adopted {tsync['pruned_items']} pruned item(s)" if tsync.get("adopted") else "")
        )
        v_fb = {
            "cmd": verify_cmd, "returncode": state["ver"].get("returncode"),
            "stderr_tail": state["ver"].get("stderr_tail") or "", "stdout_tail": state["ver"].get("stdout_tail") or "",
        }
        rw_follow = f"Auto-rework attempt {state['rework_count']}/{rework_max}: fix the failing verification command and re-verify."
        refs_arg = [{"kind": "json_receipt", "path": state["receipt_path"]}] if state["receipt_path"] else []
        rw_delta = build_resume_prompt(
            swarm=swarm, worker=rw_worker, follow_ups=[rw_follow], new_context_refs=refs_arg, tombstones=ctx["tombstones"],
            verifier_feedback=v_fb, usage_meter_line=state["meter_line"], transcript_path=t_init["path"], transcript_notice=rw_notice,
        )

        def _reseed_rw(fb_h: str = "", fb_m: str = "") -> str:
            w_eff = dict(rw_worker, harness=(fb_h or state["actual_harness"]), model=(fb_m or state["actual_model"]))
            return build_worker_prompt(
                swarm=swarm, worker=w_eff, parent_rows=ctx["parent_rows"], tombstones=ctx["tombstones"], pending_mentions=[rw_delta],
                patch_paths=ctx["patch_paths"], usage_meter_line=state["meter_line"], transcript_path=t_init["path"],
                compacted_transcript=tstore.render_compacted_context(),
            )

        if pruned_reseed or escalated:
            rw_prompt = _reseed_rw()
            res2 = rds_harness.spawn(state["actual_harness"], rw_prompt, model=state["actual_model"], fallback_pairs=state["fallback_pairs"], **base_kw)
            if rw_claim is not None:
                tstore.commit_reseed_claim(rw_claim, ok=bool(res2.get("ok")))
        else:
            rw_prompt = rw_delta
            res2 = rds_harness.resume(
                state["actual_harness"], str(state["eff_sid"]), rw_prompt, model=state["actual_model"],
                fallback_pairs=state["fallback_pairs"], reseed_prompt_fn=_reseed_rw, **base_kw,
            )
        state.update(
            res=res2, actual_harness=str(res2.get("harness") or state["actual_harness"]), actual_model=str(res2.get("model") or state["actual_model"]),
            eff_sid=(rds_harness.validate_session_id(res2.get("session_id")) or (None if (pruned_reseed or escalated) else state["eff_sid"])),
            total_tokens=state["total_tokens"] + int(res2.get("tokens_used") or 0), total_turn_elapsed=state["total_turn_elapsed"] + float(res2.get("elapsed_sec") or 0.0),
            parsed=parse_worker_protocol(res2.get("text") or "", res2.get("json")), turn_idx=state["turn_idx"] + 1,
        )
        if res2.get("ok"):
            state["ver"] = _run_turn_verification(
                res=res2, verify_cmd=verify_cmd, workdir=ctx["workdir"], timeout_sec=ctx["timeout_sec"], verifier_fn=ctx["verifier_fn"],
                protected_before=ctx["protected_before"], owned_paths=ctx["owned_paths"], baseline_dirty=ctx["baseline_dirty"], eff_write=bool(base_kw["write_enabled"]),
            )
        _record_turn_meter_and_receipt(
            ws_root=ctx["ws_root"], worker_name=worker_name, worker=worker, tstore=tstore,
            pre_sha256=pre_rw_sha, prompt=rw_prompt, user_delta=rw_follow, token_budget=token_budget, state=state,
        )
        if not res2.get("ok"):
            break
    if state["res"].get("ok") and state["ver"].get("status") == "failed":
        tail = str(state["ver"].get("stderr_tail") or "")[:240]
        return ("VERIFY_REWORK_EXHAUSTED", f"rework {state['rework_count']}/{rework_max} failed rc={state['ver'].get('returncode')} {tail}")
    return None


def _commit_turn_outcome(conn, ctx: dict[str, Any], state: dict[str, Any], auto_tombstone: tuple[str, str] | None) -> tuple[int, str | None]:
    swarm_id, worker_name, launch_id, claim_tok = ctx["swarm_id"], ctx["worker_name"], ctx["launch_id"], ctx["claim_tok"]
    ws_root, now, token_budget = ctx["ws_root"], ctx["now"], ctx["token_budget"]
    res, parsed, ver, total_tokens = state["res"], state["parsed"], state["ver"], state["total_tokens"]
    budget_exceeded, end_ts = bool(token_budget > 0 and total_tokens > token_budget), time.time()
    conn.execute("BEGIN IMMEDIATE")
    cur = store.get_worker(conn, swarm_id, worker_name)
    if not cur or cur["state"] in ("pruned", "killed") or (launch_id and cur.get("launch_id") != launch_id):
        store.release_a2a_claims(conn, swarm_id, claim_id=claim_tok)
        conn.execute("COMMIT")
        return 0, None
    cancelled, want_suspend, v_tail = bool(int(cur.get("cancel_requested") or 0)), bool(int(cur.get("suspend_on_finish") or 0)), str(ver.get("stderr_tail") or "")
    guard_failed = bool(ver.get("status") == "failed" and ("PROTECTED_FILE_" in v_tail or "WRITE_SCOPE_VIOLATION" in v_tail))
    if cancelled:
        final_state, err_msg = "killed", "CANCELLED"
    elif not res.get("ok"):
        final_state, err_msg = "failed", str(res.get("error") or res.get("stderr") or f"rc={res.get('returncode')}")[:240]
    elif auto_tombstone is not None:
        final_state, err_msg = "pruned", f"PRUNED: {auto_tombstone[0]}"
    elif guard_failed:
        final_state, err_msg = "failed", v_tail[:240] or "POST_TURN_GUARD_FAILED"
    elif budget_exceeded:
        final_state, err_msg = "failed", f"BUDGET_EXCEEDED ({total_tokens}/{token_budget})"
    else:
        final_state, err_msg = ("suspended" if want_suspend else "done"), None
    total_elapsed = round(float(cur.get("elapsed_sec") or 0.0) + max(state["total_turn_elapsed"], max(0.0, end_ts - now)), 3)
    merged_metrics = {**parsed["metrics"], **(ver["metrics"] if isinstance(ver.get("metrics"), dict) else {})}
    rcpt_ref = [{"kind": "json_receipt", "path": state["receipt_path"], "note": f"turn {state['turn_idx']} raw receipt"}] if state["receipt_path"] else []
    merged_refs = merge_context_refs(
        store._loads_json(cur.get("context_refs_json"), []), [*list(parsed.get("context_refs") or []), *rcpt_ref],
        overflow_index_path=ws_root / "receipts" / f"{worker_name}_refs_index.json",
    )
    cur_mentions = store._loads_json(cur.get("pending_mentions"), [])
    if final_state in ("done", "suspended") or (res.get("ok") and final_state == "pruned"):
        store.confirm_a2a_delivered(conn, swarm_id, claim_id=claim_tok)
        final_mentions = cur_mentions
    else:
        store.release_a2a_claims(conn, swarm_id, claim_id=claim_tok)
        final_mentions = [*ctx["pending_mentions"], *cur_mentions]
    upd = conn.execute(
        "UPDATE workers SET state=?, harness=?, model=?, harness_session_id=?, pid=NULL, child_pid=NULL, gist=?, "
        "artifact_paths=?, context_refs_json=?, last_output_path=?, verifier_status=?, verifier_returncode=?, "
        "verifier_metric_json=?, last_verifier_stderr=?, tokens_used=?, resume_count=?, auto_rework_count=?, "
        "elapsed_sec=?, returncode=?, error=?, pending_mentions=?, last_heartbeat_at=?, finished_at=?, updated_at=? "
        "WHERE swarm_id=? AND worker_name=? AND (?='' OR launch_id=?)",
        (
            final_state, state["actual_harness"], state["actual_model"], state["eff_sid"], parsed["gist"],
            json.dumps(parsed["artifact_paths"], ensure_ascii=False), json.dumps(merged_refs, ensure_ascii=False),
            state["receipt_path"] or cur.get("last_output_path"), ver["status"], ver.get("returncode"),
            json.dumps(merged_metrics, ensure_ascii=False), v_tail[:1600] or None,
            total_tokens, int(cur.get("resume_count") or 0) + state["extra_resumes"], state["rework_count"],
            total_elapsed, res.get("returncode"), err_msg, json.dumps(final_mentions, ensure_ascii=False),
            end_ts, end_ts, end_ts, swarm_id, worker_name, launch_id or "", launch_id or "",
        ),
    )
    if upd.rowcount == 0:
        store.release_a2a_claims(conn, swarm_id, claim_id=claim_tok)
        conn.execute("COMMIT")
        return 0, None
    post_budget = store.check_swarm_budget(conn, swarm_id)
    if post_budget["exceeded"]:
        trip = conn.execute("UPDATE workers SET cancel_requested=1, updated_at=? WHERE swarm_id=? AND state IN ('working','waiting') AND cancel_requested=0", (end_ts, swarm_id))
        if trip.rowcount:
            gb_txt = f"{post_budget['tokens_used']}/{post_budget['global_token_budget']}"
            store.record_board_post(conn, swarm_id, author="system", kind="system", now=end_ts, body=f"SWARM_BUDGET_EXCEEDED ({gb_txt}): flagged {trip.rowcount} active worker(s)")
    if auto_tombstone is not None:
        store.record_tombstone(
            conn, swarm_id, branch=str(cur.get("branch") or worker_name), reason=auto_tombstone[0],
            evidence=auto_tombstone[1], do_not_retry=True, created_by="verifier", now=end_ts,
        )
    store.record_board_post(
        conn, swarm_id, worker_name=worker_name, author=worker_name, kind=("gist" if final_state in ("done", "suspended") else "status"),
        body=parsed["gist"] or f"{worker_name} -> {final_state}: {err_msg or ''}".strip(), mentions=parsed["mentions"], artifact_paths=parsed["artifact_paths"], now=end_ts,
    )
    if ver["status"] in ("passed", "failed"):
        rework_max, m_txt = min(10, max(0, int(ctx["worker"].get("auto_rework_max") or 0))), json.dumps(ver.get("metrics") or {}, ensure_ascii=False)
        v_body = f"{worker_name} verifier={ver['status']} rc={ver.get('returncode')} rework={state['rework_count']}/{rework_max} metrics={m_txt}"
        store.record_board_post(conn, swarm_id, worker_name=worker_name, author="verifier", kind="verifier", now=end_ts, body=v_body)
    next_lid, sw_now = None, store.get_swarm(conn, swarm_id)
    can_drain = (
        ctx["allow_drain"] and final_state in ("done", "suspended") and cur_mentions and sw_now is not None
        and sw_now.get("status") == "active" and not post_budget["exceeded"] and not (token_budget > 0 and total_tokens >= token_budget)
    )
    if can_drain:
        next_lid = store.new_launch_id()
        conn.execute(
            "UPDATE workers SET state='waiting', cancel_requested=0, launch_id=?, resume_count=resume_count+1, updated_at=? "
            "WHERE swarm_id=? AND worker_name=? AND state IN ('done','suspended')",
            (next_lid, end_ts, swarm_id, worker_name),
        )
    store.bump_revision(conn, swarm_id, now=end_ts)
    conn.execute("COMMIT")
    if (hook := _get_kernel_hook("on_swarm_turn_complete")) is not None:
        with contextlib.suppress(Exception):
            hook(
                project_root=Path(ctx["swarm"]["project_root"]), workdir=ctx["workdir"], worker=ctx["worker"],
                res=res, ver=ver, parsed=parsed, verify_cmd=ctx["verify_cmd"], write_enabled=bool(ctx["base_kw"]["write_enabled"]),
            )
    return (0 if final_state in ("done", "suspended") else 1), next_lid


def _run_worker_turn(
    conn, db_path: Path, swarm_id: str, worker_name: str, launch_id: str,
    *, write_enabled: bool = False, runner=None, verifier_fn=None, allow_drain: bool = True,
) -> tuple[int, str | None]:
    """Execute one claimed turn; returns `(exit_code, next_launch_id_or_none)`."""
    now = time.time()
    claim_rc, ctx = _claim_worker_turn(conn, swarm_id, worker_name, launch_id, now)
    if ctx is None:
        return claim_rc, None
    swarm, worker = ctx["swarm"], ctx["worker"]
    workdir, ws_root = Path(worker["workdir"]), Path(swarm["workspace_root"])
    session_dir, patch_dir = ws_root / ".sessions", workdir / ".rds-swarm" / "parents"
    patch_paths = [str(p) for p in sorted(patch_dir.glob("*.patch"))] if patch_dir.is_dir() else []
    abort_fn, on_spawn, on_activity = _make_turn_callbacks(conn, db_path, swarm_id, worker_name, launch_id, ctx["claim_tok"], ctx["pending_mentions"])

    eff_write, timeout_sec = bool(write_enabled or int(worker.get("write_enabled") or 0)), int(worker.get("timeout_sec") or swarm["timeout_sec"])
    h_cfg = _resolve_turn_harness(swarm, worker, worker_name=worker_name, eff_write=eff_write)
    eff_harness, eff_model = h_cfg["harness"], h_cfg["model"]
    existing_sid, verify_cmd = rds_harness.validate_session_id(worker.get("harness_session_id")), (worker.get("verify_cmd") or swarm.get("verify_cmd") or "").strip()
    base_kw: dict[str, Any] = {
        "cwd": workdir, "tools": (WRITE_TOOLS if eff_write else READONLY_TOOLS), "write_enabled": eff_write,
        "timeout": 0, "idle_timeout": (_exec.UNSET_IDLE_TIMEOUT if timeout_sec == 300 else timeout_sec),
        "session_dir": session_dir, "fast": h_cfg["fast"], "effort": h_cfg["effort"], "role": worker_name,
        "on_spawn": on_spawn, "on_activity": on_activity, "runner": runner,
    }
    try:
        tstore = _tier.TranscriptStore(
            session_dir, swarm_id=swarm_id, worker_name=worker_name,
            model_tier=_tier.classify_model_tier(eff_model), workdir=workdir, project_root=Path(swarm["project_root"]),
        )
        t_init = tstore.init_or_load(task_contract=f"worker={worker_name} | verify={verify_cmd or 'none'}\n{worker['brief'][:2000]}")
    except Exception as exc:
        return abort_fn(f"TRANSCRIPT_INIT_ERROR: {type(exc).__name__}: {exc}")

    prev_cost_raw = t_init["doc"].get("cumulative_cost_usd")
    prev_cost_usd: float | None = float(prev_cost_raw) if isinstance(prev_cost_raw, (int, float)) else 0.0
    prev_has_unk, prior_rb = bool(t_init["doc"].get("has_unknown_cost", False)), tstore.read_last_error(consume=True)
    reseed_claim = tstore.claim_reseed_pending(ctx["claim_tok"])
    reseed_after_prune = reseed_claim is not None
    is_native_resume = bool(existing_sid and int(worker.get("resume_count") or 0) > 0 and not reseed_after_prune)
    worker_with_model = dict(worker, model=eff_model)
    pre_meter_line = _tier.format_usage_meter_line(_tier.compute_usage_meter(
        eff_model, None, elapsed_sec=float(worker.get("elapsed_sec") or 0.0), token_budget=ctx["token_budget"],
        cumulative_tokens=ctx["prev_tokens"], prev_tokens=ctx["prev_tokens"], prev_cost_usd=prev_cost_usd,
        prev_has_unknown_cost=prev_has_unk, turn=int(worker.get("resume_count") or 0) + 1,
    ))
    t_notice = f"[transcript-rollback] invalid edit reverted to last_good: {prior_rb}" if prior_rb else ""
    delta_summary = "; ".join([*[f"A2A({m['from_worker']}): {m['message']}" for m in ctx["a2a_pending"]], *ctx["pending_mentions"]])[:2000]
    owned_paths = store.normalize_write_scopes(store._loads_json(worker.get("owned_paths_json"), []))
    explicit_protect = store.normalize_write_scopes(store._loads_json(worker.get("protect_paths_json"), []))
    protected_before, baseline_dirty = _capture_post_turn_baseline(workdir, write_enabled=eff_write, owned_paths=owned_paths, explicit_protect=explicit_protect)
    ctx.update(
        swarm_id=swarm_id, worker_name=worker_name, launch_id=launch_id, now=now, allow_drain=allow_drain,
        workdir=workdir, ws_root=ws_root, patch_paths=patch_paths, verify_cmd=verify_cmd, timeout_sec=timeout_sec,
        verifier_fn=verifier_fn, base_kw=base_kw, tstore=tstore, t_init=t_init, worker_with_model=worker_with_model,
        protected_before=protected_before, owned_paths=owned_paths, baseline_dirty=baseline_dirty,
    )

    def _build_full_prompt(fb_h: str = "", fb_m: str = "", *, compact: bool = True) -> str:
        w_eff = dict(worker_with_model, harness=(fb_h or eff_harness), model=(fb_m or eff_model))
        return build_worker_prompt(
            swarm=swarm, worker=w_eff, parent_rows=ctx["parent_rows"], tombstones=ctx["tombstones"],
            pending_mentions=ctx["pending_mentions"], patch_paths=patch_paths, a2a_messages=ctx["a2a_pending"],
            usage_meter_line=pre_meter_line, transcript_path=t_init["path"],
            compacted_transcript=(tstore.render_compacted_context() if compact else ""),
        )

    if is_native_resume:
        inc_refs = [r for raw_j in [*(am.get("context_refs_json") for am in ctx["a2a_pending"]), worker.get("context_refs_json")] for r in store._loads_json(raw_j, [])]
        prompt = build_resume_prompt(
            swarm=swarm, worker=worker_with_model, follow_ups=ctx["pending_mentions"], a2a_messages=ctx["a2a_pending"],
            new_context_refs=normalize_context_refs(inc_refs), tombstones=ctx["tombstones"],
            usage_meter_line=pre_meter_line, transcript_path=t_init["path"], transcript_notice=t_notice,
        )
        res = rds_harness.resume(eff_harness, str(existing_sid), prompt, model=eff_model, fallback_pairs=h_cfg["fallback_pairs"], reseed_prompt_fn=_build_full_prompt, **base_kw)
    else:
        prompt = _build_full_prompt(compact=reseed_after_prune)
        res = rds_harness.spawn(eff_harness, prompt, model=eff_model, fallback_harnesses=h_cfg["fallback_chain"], fallback_pairs=h_cfg["fallback_pairs"], **base_kw)
        if reseed_claim is not None:
            tstore.commit_reseed_claim(reseed_claim, ok=bool(res.get("ok")))

    actual_harness, actual_model = str(res.get("harness") or eff_harness), str(res.get("model") or eff_model)
    eff_sid = rds_harness.validate_session_id(res.get("session_id")) or (None if reseed_after_prune else existing_sid)
    ver = _run_turn_verification(
        res=res, verify_cmd=verify_cmd, workdir=workdir, timeout_sec=timeout_sec, verifier_fn=verifier_fn,
        protected_before=protected_before, owned_paths=owned_paths, baseline_dirty=baseline_dirty, eff_write=eff_write,
    )
    eff_ev_rc = int(res.get("returncode") or 0) or (int(ver.get("returncode") or 1) if ver.get("status") == "failed" else 0)
    _record_worker_event(
        ws_root, exit_code=eff_ev_rc, stdout_text=str(res.get("text") or "")[:1500], stderr_text=str(ver.get("stderr_tail") or ""),
        provider=actual_harness, worker_id=worker_name, duration_ms=int(float(res.get("elapsed_sec") or 0.0) * 1000), tokens=int(res.get("tokens_used") or 0),
    )
    turn_state: dict[str, Any] = {
        "res": res, "parsed": parse_worker_protocol(res.get("text") or "", res.get("json")), "ver": ver,
        "actual_harness": actual_harness, "actual_model": actual_model, "eff_sid": eff_sid,
        "total_tokens": ctx["prev_tokens"] + int(res.get("tokens_used") or 0), "total_turn_elapsed": float(res.get("elapsed_sec") or 0.0),
        "turn_idx": int(worker.get("resume_count") or 0) + 1, "meter_line": "", "tsync": {}, "receipt_path": None,
        "prev_cost_usd": prev_cost_usd, "prev_has_unk": prev_has_unk, "prev_meter_tokens": ctx["prev_tokens"],
        "rework_count": int(worker.get("auto_rework_count") or 0), "extra_resumes": 0, "fallback_pairs": h_cfg["fallback_pairs"],
    }
    _record_turn_meter_and_receipt(
        ws_root=ws_root, worker_name=worker_name, worker=worker, tstore=tstore,
        pre_sha256=t_init["pre_sha256"], prompt=prompt, user_delta=delta_summary, token_budget=ctx["token_budget"], state=turn_state,
    )
    return _commit_turn_outcome(conn, ctx, turn_state, _run_auto_rework_loop(conn, ctx, turn_state))


def run_worker_once(db_path: Path, swarm_id: str, worker_name: str, launch_id: str, *, write_enabled: bool = False, runner=None, verifier_fn=None) -> int:
    """Claim one waiting coroutine, run spawn/resume + verifier/auto-rework, and drain queued mentions."""
    conn = store.connect(db_path)
    try:
        cur_lid, rc = launch_id, 0
        for turn in range(17):
            rc, next_lid = _run_worker_turn(
                conn, db_path, swarm_id, worker_name, cur_lid,
                write_enabled=write_enabled, runner=runner, verifier_fn=verifier_fn, allow_drain=(turn < 16),
            )
            if not next_lid:
                return rc
            cur_lid = next_lid
        return rc
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Detached coroutine supervisor runner for one RDS Swarm worker.")
    for fl, kw in (
        ("--db", {"type": Path, "required": True}), ("--swarm-id", {"required": True}),
        ("--worker-name", {"required": True}), ("--launch-id", {"default": ""}), ("--write", {"action": "store_true"}),
    ):
        ap.add_argument(fl, **kw)
    args = ap.parse_args(argv)
    return run_worker_once(args.db, args.swarm_id, args.worker_name, args.launch_id, write_enabled=args.write)


if __name__ == "__main__":
    raise SystemExit(main())
