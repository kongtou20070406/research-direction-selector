"""Swarm runtime helpers: model resolution, lossless context_refs prompts, process-tree killing, verifier, and supervisor spawn."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_compute_leases  # noqa: E402
import rds_fs_util  # noqa: E402
import rds_profile  # noqa: E402
import rds_taste  # noqa: E402
import rds_tier_scaffold as _tier  # noqa: E402

_WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_WIN_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
DEFAULT_FALLBACK_MODEL = "stepthesis/step-5"
READONLY_TOOLS = "read,bash,grep,find,ls"
WRITE_TOOLS = "read,edit,write,bash,grep,find,ls"
VALID_CONTEXT_REF_KINDS = ("file", "json_receipt", "patch", "obelisk", "artifact")


def resolve_swarm_model(explicit_model: str = "") -> str:
    """Resolve model in strict priority: explicit -> swarm-worker -> pi-worker -> stepthesis/step-5."""
    exp = (explicit_model or "").strip()
    if exp:
        return exp
    for role in ("swarm-worker", "pi-worker"):
        cand = (rds_profile.role_model(role) or "").strip()
        if cand and cand != role and not rds_profile.is_unmapped_role(cand):
            return cand
    return DEFAULT_FALLBACK_MODEL


def truncate_gist(text: str, *, max_lines: int = 12, max_chars: int = 1600) -> str:
    """Truncate human dashboard preview text (NEVER used as sole inter-agent context)."""
    raw = (text or "").strip()
    if not raw:
        return ""
    lines = raw.splitlines()
    truncated = False
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True
    out = "\n".join(lines).strip()
    if len(out) > max_chars:
        out = out[: max_chars - 14].rstrip()
        truncated = True
    return f"{out}\n[truncated]" if truncated else out


def sanitize_metrics(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, Any] = {}
    for k, v in list(raw.items())[:24]:
        key = str(k).strip()[:64]
        if not key:
            continue
        if isinstance(v, bool):
            clean[key] = v
        elif isinstance(v, (int, float)) and math.isfinite(float(v)):
            clean[key] = v
        elif isinstance(v, str):
            clean[key] = v.strip()[:120]
    return clean


def normalize_context_refs_checked(raw_refs: Any, *, max_items: int = 40) -> dict[str, Any]:
    """Normalize lossless context pointers and explicitly report any overflow instead of silent truncation."""
    if not raw_refs:
        return {"refs": [], "truncated": False, "dropped_count": 0, "overflow_refs": []}
    items = raw_refs if isinstance(raw_refs, (list, tuple)) else [raw_refs]
    all_clean: list[dict[str, str]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for item in items:
        rec: dict[str, str] = {}
        if isinstance(item, str):
            s = item.strip()
            if not s:
                continue
            if s.lower().startswith("obelisk:"):
                rec = {"kind": "obelisk", "query": s.split(":", 1)[1].strip()[:300]}
            elif s.lower().endswith(".patch"):
                rec = {"kind": "patch", "path": s[:400]}
            elif s.lower().endswith(".json"):
                rec = {"kind": "json_receipt", "path": s[:400]}
            else:
                rec = {"kind": "file", "path": s[:400]}
        elif isinstance(item, dict):
            kind = str(item.get("kind") or "").strip().lower()
            path = str(item.get("path") or "").strip()[:400]
            query = str(item.get("query") or "").strip()[:300]
            lines = str(item.get("lines") or "").strip()[:40]
            note = str(item.get("note") or "").strip()[:200]
            if not kind:
                kind = "obelisk" if query else ("patch" if path.lower().endswith(".patch") else ("json_receipt" if path.lower().endswith(".json") else "file"))
            if kind not in VALID_CONTEXT_REF_KINDS:
                kind = "artifact"
            if kind == "obelisk" and not query and path:
                query, path = path[:300], ""
            if not path and not query:
                continue
            rec = {"kind": kind}
            if path:
                rec["path"] = path
            if query:
                rec["query"] = query
            if lines:
                rec["lines"] = lines
            if note:
                rec["note"] = note
        else:
            continue
        sig = (rec.get("kind", ""), rec.get("path", ""), rec.get("query", ""), rec.get("lines", ""))
        if sig not in seen:
            seen.add(sig)
            all_clean.append(rec)
    cap = max(1, int(max_items))
    kept = all_clean[:cap]
    overflow = all_clean[cap:]
    return {"refs": kept, "truncated": bool(overflow), "dropped_count": len(overflow), "overflow_refs": overflow}


def normalize_context_refs(raw_refs: Any, *, max_items: int = 40) -> list[dict[str, str]]:
    """Normalize raw context pointers (`file`, `json_receipt`, `patch`, `obelisk`, `artifact`)."""
    return normalize_context_refs_checked(raw_refs, max_items=max_items)["refs"]


def merge_context_refs(
    existing: Any,
    incoming: Any,
    *,
    max_items: int = 40,
    overflow_index_path: Path | None = None,
) -> list[dict[str, str]]:
    """Merge refs losslessly; if total exceeds `max_items`, persist full list to `overflow_index_path` with pointer."""
    raw = [
        *normalize_context_refs_checked(existing, max_items=10_000)["refs"],
        *normalize_context_refs_checked(incoming, max_items=10_000)["refs"],
    ]
    chk = normalize_context_refs_checked(raw, max_items=max_items)
    if not chk["truncated"]:
        return chk["refs"]
    kept = list(chk["refs"])
    if overflow_index_path is not None:
        full_refs = [*kept, *chk["overflow_refs"]]
        try:
            overflow_index_path.parent.mkdir(parents=True, exist_ok=True)
            overflow_index_path.write_text(json.dumps({"total": len(full_refs), "refs": full_refs}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            kept = kept[: max(1, max_items - 1)] + [{
                "kind": "json_receipt",
                "path": str(overflow_index_path),
                "note": f"lossless overflow index ({chk['dropped_count'] + 1} additional context_refs)",
            }]
        except OSError:
            pass
    return kept


def collect_parent_context_refs(
    parent_rows: list[dict[str, Any]],
    patches: list[str] = (),
    extra_refs: Any = (),
    *,
    max_items: int = 40,
    overflow_index_path: Path | None = None,
) -> list[dict[str, str]]:
    """Collect all parent context_refs, raw receipts, artifacts, patches, and explicit refs without silent loss."""
    combined: list[Any] = []
    for p in parent_rows:
        pname = str(p.get("worker_name") or "parent")
        try:
            combined.extend(json.loads(p.get("context_refs_json") or "[]"))
        except ValueError:
            pass
        if p.get("last_output_path"):
            combined.append({"kind": "json_receipt", "path": str(p["last_output_path"]), "note": f"parent `{pname}` raw receipt"})
        try:
            for ap in json.loads(p.get("artifact_paths") or "[]"):
                combined.append({"kind": "artifact", "path": str(ap), "note": f"parent `{pname}` artifact"})
        except ValueError:
            pass
    for pp in patches:
        combined.append({"kind": "patch", "path": str(pp), "note": "staged parent git diff patch"})
    return merge_context_refs(combined, extra_refs or [], max_items=max_items, overflow_index_path=overflow_index_path)


def parse_worker_protocol(text: str, parsed_json: dict[str, Any] | None) -> dict[str, Any]:
    """Parse structured worker output (`gist`, `artifact_paths`, `context_refs`, `mentions`, `metrics`)."""
    obj = parsed_json if isinstance(parsed_json, dict) else {}
    gist_raw = str(obj.get("gist") or text or "").strip()
    gist = truncate_gist(gist_raw)
    raw_arts = obj.get("artifact_paths")
    art_seq = [raw_arts] if isinstance(raw_arts, str) else (raw_arts if isinstance(raw_arts, (list, tuple)) else [])
    arts = [str(p).strip() for p in art_seq if isinstance(p, str) and str(p).strip()][:20]
    refs = normalize_context_refs(obj.get("context_refs"))
    raw_ments = obj.get("mentions")
    ment_seq = [raw_ments] if isinstance(raw_ments, str) else (raw_ments if isinstance(raw_ments, (list, tuple)) else [])
    mentions = [str(m).strip().lstrip("@") for m in ment_seq if isinstance(m, str) and str(m).strip()][:12]
    metrics = sanitize_metrics(obj.get("metrics"))
    return {"gist": gist, "artifact_paths": arts, "context_refs": refs, "mentions": mentions, "metrics": metrics}


def kill_process_tree(
    child_pid: int | None, supervisor_pid: int | None, *, runner=None, pid_alive_fn=None
) -> tuple[list[int], list[int]]:
    """Terminate worker child process tree first, then supervisor; return `(attempted_pids, still_alive_pids)`."""
    attempted: list[int] = []
    seen: set[int] = set()
    targets = [p for p in (child_pid, supervisor_pid) if isinstance(p, int) and p > 0]
    for pid in targets:
        if pid in seen:
            continue
        seen.add(pid)
        attempted.append(pid)
        if runner is not None:
            runner(pid)
            continue
        rds_fs_util.kill_pid_tree(pid, sigkill_only=False, wait_sigterm=0.2, timeout=10.0)
    if pid_alive_fn is not None:
        still_alive = [pid for pid in attempted if pid_alive_fn(pid)]
    elif runner is not None:
        still_alive = []
    else:
        still_alive = [pid for pid in attempted if rds_compute_leases._pid_alive(pid)]
    return attempted, still_alive


def run_verifier(cmd: str, cwd: Path, *, timeout_sec: int = 120) -> dict[str, Any]:
    """Execute trusted local verifier command; kill whole process tree on timeout and extract optional JSON metrics."""
    cmd_s = (cmd or "").strip()
    if not cmd_s:
        return {"status": "skipped", "returncode": None, "metrics": {}, "stderr_tail": "", "stdout_tail": ""}
    if os.name == "nt":
        comspec = os.environ.get("ComSpec") or "cmd.exe"
        proc_cmd: list[str] | str = f'"{comspec}" /d /s /c "{cmd_s}"'
        extra: dict[str, Any] = {"creationflags": _WIN_NO_WINDOW | _WIN_NEW_GROUP}
    else:
        proc_cmd = ["/bin/sh", "-c", cmd_s]
        extra = {"start_new_session": True}
    try:
        proc = subprocess.Popen(
            proc_cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, shell=False, **extra,
        )
    except OSError as exc:
        return {"status": "failed", "returncode": 127, "metrics": {}, "error": type(exc).__name__, "stderr_tail": str(exc)[:400], "stdout_tail": ""}
    try:
        stdout, stderr = proc.communicate(timeout=max(1, int(timeout_sec)))
    except subprocess.TimeoutExpired:
        kill_process_tree(proc.pid, None)
        try:
            proc.communicate(timeout=3)
        except Exception:
            pass
        return {"status": "failed", "returncode": 124, "metrics": {}, "error": "VERIFIER_TIMEOUT", "stderr_tail": "VERIFIER_TIMEOUT", "stdout_tail": ""}

    metrics: dict[str, Any] = {}
    for line in reversed((stdout or "").splitlines()):
        s = line.strip()
        if not s:
            continue
        if s.startswith("{") and s.endswith("}"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    metrics = sanitize_metrics(obj.get("metrics") if isinstance(obj.get("metrics"), dict) else obj)
            except ValueError:
                pass
        break
    return {
        "status": "passed" if proc.returncode == 0 else "failed",
        "returncode": int(proc.returncode),
        "metrics": metrics,
        "stderr_tail": (stderr or "").strip()[-1600:],
        "stdout_tail": (stdout or "").strip()[-1200:],
    }


def _format_context_ref_line(ref: dict[str, str], project_root: str) -> str:
    kind = ref.get("kind", "file")
    note = f" — {ref['note']}" if ref.get("note") else ""
    if kind == "obelisk":
        q = ref.get("query", "")
        return f'- [obelisk] query="{q}" -> run `rds recall "{q}" --project "{project_root}" --no-refresh --ai`{note}'
    loc = ref.get("path", "")
    if ref.get("lines"):
        loc = f"{loc}:{ref['lines']}"
    return f"- [{kind}] {loc}{note}"


def _format_tombstone_line(t: dict[str, Any]) -> str:
    rule = "DO NOT RETRY" if t.get("do_not_retry", True) else "ONLY RETRY WITH NEW DISCRIMINATING EVIDENCE"
    return f"- [tombstone#{t['id']}] branch={t['branch']} | {rule} | reason={t['reason']} | evidence={t['evidence']}"


def _collect_worker_refs(
    worker: dict[str, Any], parent_rows: list[dict[str, Any]], patch_paths: list[str], a2a_messages: list[dict[str, Any]]
) -> dict[str, Any]:
    raw_refs: list[Any] = []
    try:
        raw_refs.extend(json.loads(worker.get("context_refs_json") or "[]"))
    except ValueError:
        pass
    for p in parent_rows:
        if p.get("last_output_path"):
            raw_refs.append({"kind": "json_receipt", "path": str(p["last_output_path"]), "note": f"raw receipt from parent `{p['worker_name']}`"})
        try:
            for ap in json.loads(p.get("artifact_paths") or "[]"):
                raw_refs.append({"kind": "artifact", "path": str(ap), "note": f"artifact from `{p['worker_name']}`"})
        except ValueError:
            pass
        try:
            raw_refs.extend(json.loads(p.get("context_refs_json") or "[]"))
        except ValueError:
            pass
    for pp in patch_paths:
        raw_refs.append({"kind": "patch", "path": str(pp), "note": "staged parent git diff patch"})
    for am in a2a_messages:
        try:
            raw_refs.extend(json.loads(am.get("context_refs_json") or "[]"))
        except ValueError:
            pass
    return normalize_context_refs_checked(raw_refs)


def build_worker_prompt(
    *,
    swarm: dict[str, Any],
    worker: dict[str, Any],
    parent_rows: list[dict[str, Any]],
    tombstones: list[dict[str, Any]],
    pending_mentions: list[str],
    patch_paths: list[str] = (),
    a2a_messages: list[dict[str, Any]] = (),
    usage_meter_line: str = "",
    transcript_path: str = "",
    compacted_transcript: str = "",
) -> str:
    """Assemble tier-asymmetric coroutine prompt (`freehand_minimal` for frontier models, `structured_guardrails` for workers)."""
    parts: list[str] = []
    project_root = str(swarm["project_root"])
    eff_model = str(worker.get("model") or swarm.get("default_model") or "").strip()
    tier = _tier.classify_model_tier(eff_model)
    depth = int(worker.get("depth") or 1)
    max_depth = int(worker.get("max_depth") or swarm.get("default_max_depth") or 3)
    budget = int(worker.get("token_budget") or 0)
    used = int(worker.get("tokens_used") or 0)
    harness = str(worker.get("harness") or swarm.get("default_harness") or "pi")
    parent_call = worker.get("parent_call_id") or "root"
    verify_cmd = str(worker.get("verify_cmd") or swarm.get("verify_cmd") or "").strip()
    eff_ir = str(worker.get("ir_contract") or swarm.get("ir_contract") or "").strip()
    try:
        owned_paths = [str(p) for p in json.loads(worker.get("owned_paths_json") or "[]") if str(p).strip()]
    except ValueError:
        owned_paths = []
    meter_s = usage_meter_line or _tier.format_usage_meter_line(
        _tier.compute_usage_meter(eff_model, None, elapsed_sec=float(worker.get("elapsed_sec") or 0.0), token_budget=budget, cumulative_tokens=used)
    )
    ref_chk = _collect_worker_refs(worker, parent_rows, list(patch_paths), list(a2a_messages))
    norm_refs = ref_chk["refs"]

    if tier == "frontier":
        hdr = [
            "## Runtime Environment (tier=frontier · minimal-scaffold)",
            f"- Worker: {worker['worker_name']} | swarm={swarm['swarm_id']} | harness={harness} | model={eff_model or 'auto'}",
            f"- Workdir: {worker['workdir']} (mode={worker['workspace_mode']}, depth={depth}/{max_depth}, parent={parent_call})",
            f"- {meter_s}",
        ]
        if verify_cmd:
            hdr.append(f"- Kernel Verifier (must exit 0): `{verify_cmd}`")
        if eff_ir:
            hdr.append(f"- Canonical IR (`{eff_ir}`) — Anti-Shadow-IR Mandate: conform strictly; never invent parallel shadow IRs.")
        if owned_paths:
            hdr.append(f"- Owned Write Scope: `{', '.join(owned_paths)}`")
        if transcript_path:
            hdr.append(
                f"- Self-Managed Transcript: `{transcript_path}` "
                "(prune stale non-immutable `items` in-place to free context; invalid edits auto-revert to the supervisor's last-good snapshot)."
            )
        hdr.append(f'- Lock-Free Recall: `rds recall "<query>" --project "{project_root}" --no-refresh --ai`')
        parts.append("\n".join(hdr))
        if compacted_transcript:
            parts.append(f"## Retained Pruned Transcript\n{compacted_transcript}")
        if tombstones:
            t_lines = ["## Tombstones (Mandatory Branch Constraints)"]
            t_lines.extend(_format_tombstone_line(t) for t in tombstones)
            parts.append("\n".join(t_lines))
        if norm_refs:
            r_lines = ["## Primary Context Pointers"]
            for ref in norm_refs:
                r_lines.append(_format_context_ref_line(ref, project_root))
            if ref_chk["truncated"]:
                r_lines.append(f"- [overflow] {ref_chk['dropped_count']} extra refs stored in receipt index JSON above.")
            parts.append("\n".join(r_lines))
        if a2a_messages or pending_mentions:
            m_lines = ["## Messages"]
            m_lines.extend(f"- [from `{am['from_worker']}`] {am['message']}" for am in a2a_messages)
            m_lines.extend(f"- {msg}" for msg in pending_mentions)
            parts.append("\n".join(m_lines))
        parts.append(f"## Task\n{worker['brief']}")
        parts.append(
            "## Final Output (JSON object)\n"
            '{"gist": "<=12 concise lines", "artifact_paths": ["rel/path"], '
            '"context_refs": [{"kind": "file|json_receipt|patch|obelisk", "path": "path", "lines": "L1-L40"}], '
            '"mentions": [], "metrics": {}}'
        )
        return "\n\n".join(parts) + "\n"

    taste = rds_taste.build_taste_block(query=worker["brief"][:200], project_root=Path(project_root), compact=True, anchor_limit=2)
    if taste:
        parts.append(f"## Active Scientific Taste\n{taste}")

    parts.append(
        f"## Swarm Coroutine Assignment\n"
        f"- Swarm: {swarm['title']} ({swarm['swarm_id']})\n"
        f"- Worker: {worker['worker_name']} (harness={harness}, wave={worker['wave']}, "
        f"depth={depth}/{max_depth}, parent_call={parent_call}, workspace={worker['workspace_mode']})\n"
        f"- Budget: tokens_used={used}/{budget if budget > 0 else 'unlimited'}\n"
        f"- {meter_s}\n"
        f"- Workdir: {worker['workdir']}"
    )

    if eff_ir or owned_paths:
        ir_lines = ["## Value-Stream & Canonical IR Contract (Anti-Conway Ownership)"]
        if eff_ir:
            ir_lines.append(f"- Canonical IR / Schema Source of Truth: `{eff_ir}`")
            ir_lines.append(
                "- Anti-Shadow-IR Mandate: Read and conform strictly to the Canonical IR above. "
                "NEVER invent a parallel local shadow IR, duplicate entrypoint, or unanchored compatibility shim; "
                "if a semantic field is missing, surface an explicit IR extension request in `context_refs` / `mentions`."
            )
        if owned_paths:
            ir_lines.append(f"- Single-Writer Owned Scope (ONLY edit matching paths): `{', '.join(owned_paths)}`")
        parts.append("\n".join(ir_lines))

    parts.append(
        "## Read-Only Analysis & Historical Recall Tools (Obelisk 1.0)\n"
        "- When `bash` is enabled in read-only mode, NEVER create or modify repository files.\n"
        "- On Windows, `bash`/`sh` is POSIX (Git Bash): ALWAYS use `2>/dev/null` (NEVER write `2>nul` or `>nul`, "
        "which creates a literal `nul` file in the repo).\n"
        "- Compute exact statistics / multi-variable correlations on raw JSON/CSV/log files via read-only inline Python "
        "(`PYTHONDONTWRITEBYTECODE=1` with `-B`) instead of eyeballing raw numbers.\n"
        f'- Recall prior sessions or decisions lock-free via `obelisk --search "<query>" --no-refresh --limit 5 --project-path "{project_root}"` '
        f'or `rds recall "<query>" --project "{project_root}" --no-refresh --ai` '
        f'(and `rds recall failures --domain-only --project "{project_root}" --no-refresh --ai` for historical errors).'
    )
    if compacted_transcript:
        parts.append(f"## Retained Pruned Transcript\n{compacted_transcript}")

    if tombstones:
        lines = ["## Pruned Branch Tombstones (MANDATORY CONSTRAINTS)"]
        lines.extend(_format_tombstone_line(t) for t in tombstones)
        parts.append("\n".join(lines))

    if norm_refs:
        lines = [
            "## Lossless Context References (Read Primary Sources Directly — Do NOT Rely on Truncated Summaries)"
        ]
        for ref in norm_refs:
            lines.append(_format_context_ref_line(ref, project_root))
        if ref_chk["truncated"]:
            lines.append(f"- [overflow-notice] {ref_chk['dropped_count']} additional context_refs omitted from inline prompt; check receipt/index JSON files above.")
        lines.append(f'- [code-as-query] Historical recall if needed: `rds recall "<query>" --project "{project_root}" --no-refresh --ai`')
        parts.append("\n".join(lines))

    if parent_rows:
        lines = ["## Parent Lineage (Inspect Raw Receipts / Patches / Artifacts Above First)"]
        for p in parent_rows:
            p_arts = p.get("artifact_paths") or "[]"
            p_rcpt = p.get("last_output_path") or "(none)"
            lines.append(
                f"- Parent `{p['worker_name']}` (wave {p['wave']}, depth={p.get('depth', 1)}, verifier={p.get('verifier_status')}):\n"
                f"  raw_receipt: {p_rcpt}\n"
                f"  artifacts: {p_arts}\n"
                f"  preview_gist (dashboard only): {(p.get('gist') or '').strip()}"
            )
        if patch_paths:
            lines.append("- Parent diff patches staged at: " + ", ".join(patch_paths))
        parts.append("\n".join(lines))

    if a2a_messages or pending_mentions:
        lines = ["## Direct A2A & Follow-Up Instructions"]
        for am in a2a_messages:
            lines.append(f"- [A2A from `{am['from_worker']}`] {am['message']}")
        for msg in pending_mentions:
            lines.append(f"- {msg}")
        parts.append("\n".join(lines))

    parts.append(f"## Brief\n{worker['brief']}")
    parts.append(
        "## Required Final Output Protocol (JSON only)\n"
        "Return a single JSON object as your final answer:\n"
        '{"gist": "<=12 concise lines for human dashboard preview only", '
        '"artifact_paths": ["repo-relative/path"], '
        '"context_refs": [{"kind": "file|json_receipt|patch|obelisk", "path": "path/to/primary_source", "lines": "L1-L40"}], '
        '"mentions": ["optional-peer-worker"], '
        '"metrics": {"optional_metric": 0.0}}'
    )
    return "\n\n".join(parts) + "\n"


def build_resume_prompt(
    *,
    swarm: dict[str, Any],
    worker: dict[str, Any],
    follow_ups: list[str],
    a2a_messages: list[dict[str, Any]] = (),
    new_context_refs: list[dict[str, str]] = (),
    tombstones: list[dict[str, Any]] = (),
    verifier_feedback: dict[str, Any] | None = None,
    usage_meter_line: str = "",
    transcript_path: str = "",
    transcript_notice: str = "",
) -> str:
    """Build compact delta prompt for native session `resume` with Usage Meter and transcript feedback."""
    parts: list[str] = [
        f"## Coroutine Resume (`{worker['worker_name']}` · swarm={swarm['swarm_id']} · resume#{int(worker.get('resume_count') or 0)})"
    ]
    if usage_meter_line:
        parts.append(usage_meter_line)
    if transcript_notice:
        parts.append(f"- {transcript_notice}")
    if transcript_path and _tier.classify_model_tier(str(worker.get("model") or swarm.get("default_model") or "")) == "frontier":
        parts.append(f"- Self-Managed Transcript: `{transcript_path}` (edit non-immutable `items` to prune stale turns if context grows).")
    if verifier_feedback:
        parts.append(
            "## Deterministic Verifier Failed — Fix Using Exact Error Below\n"
            f"- Command: `{verifier_feedback.get('cmd', '')}`\n"
            f"- Return code: {verifier_feedback.get('returncode')}\n"
            f"- Stderr tail:\n```\n{(verifier_feedback.get('stderr_tail') or '(empty)')[:1600]}\n```\n"
            f"- Stdout tail:\n```\n{(verifier_feedback.get('stdout_tail') or '(empty)')[:1000]}\n```"
        )
    if new_context_refs:
        lines = ["## New Lossless Context References (Read Directly)"]
        for ref in normalize_context_refs(new_context_refs):
            lines.append(_format_context_ref_line(ref, str(swarm["project_root"])))
        parts.append("\n".join(lines))
    if tombstones:
        lines = ["## Active Pruned Branch Tombstones"]
        lines.extend(_format_tombstone_line(t) for t in tombstones)
        parts.append("\n".join(lines))
    if a2a_messages or follow_ups:
        lines = ["## Follow-Up / A2A Instructions"]
        for am in a2a_messages:
            lines.append(f"- [A2A from `{am['from_worker']}`] {am['message']}")
        for msg in follow_ups:
            lines.append(f"- {msg}")
        parts.append("\n".join(lines))
    parts.append(
        "Return a single JSON object as your final answer with keys "
        '`gist`, `artifact_paths`, `context_refs`, `mentions`, and `metrics`.'
    )
    return "\n\n".join(parts) + "\n"


def _is_windows() -> bool:
    return os.name == "nt"


def spawn_supervisor(
    *,
    db_path: Path,
    swarm_id: str,
    worker_name: str,
    launch_id: str,
    log_path: Path,
    write_enabled: bool = False,
) -> int:
    """Spawn detached Python supervisor process for one swarm worker."""
    runner_script = _HERE / "rds_swarm_runner.py"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    argv = [
        sys.executable, "-E", "-s", "-X", "utf8", "-B", str(runner_script),
        "--db", str(db_path),
        "--swarm-id", swarm_id,
        "--worker-name", worker_name,
        "--launch-id", launch_id,
    ]
    if write_enabled:
        argv.append("--write")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "close_fds": True, "shell": False, "env": env}
    win_breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    is_win = _is_windows()
    if is_win:
        kw["creationflags"] = _WIN_NO_WINDOW | _WIN_NEW_GROUP | win_breakaway
    else:
        kw["start_new_session"] = True
    with log_path.open("a", encoding="utf-8") as log_fh:
        try:
            proc = subprocess.Popen(argv, stdout=log_fh, stderr=log_fh, **kw)
        except OSError:
            if not is_win or not (int(kw.get("creationflags", 0)) & win_breakaway):
                raise
            kw["creationflags"] = _WIN_NO_WINDOW | _WIN_NEW_GROUP
            proc = subprocess.Popen(argv, stdout=log_fh, stderr=log_fh, **kw)
    return int(proc.pid)
