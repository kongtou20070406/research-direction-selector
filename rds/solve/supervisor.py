"""Zero-token runtime supervisor (`rds decide`) & delegated worker deliverable acceptance gate.

Combines:
  - Runtime hidden-crash inspection, 3/5 retry-cascade / chatter / zombie LLM circuit breakers,
    shell hygiene checks, Conway AST/glob IR boundary checks, job-lease renewal, overnight Pareto
    parking (never mutating `GOAL.md`), and 2-round stall `C_task` auto-trigger.
  - Worker deliverable acceptance (`accept_deliverable`) enforcing scope allowlist, protected SHA,
    zero `.pyc`/cache residue, Conway IR boundaries, optional pytest, and signed `ArtifactReceipt`
    (or injected `doc_auditor` callback) without importing `rds.doc`.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from rds.kernel import fs as _fs
from rds.kernel import state as _state
from rds.kernel import workspace as _ws
from rds.solve import audit as _audit
from rds.solve import zero_to_one as _z2o

sys.dont_write_bytecode = True

# Convenience re-exports of upstream audit / triage helpers.
scan_upstream_drift = _audit.scan_upstream_drift
build_reflection_nudge = _audit.build_reflection_nudge
evaluate_decision = _audit.evaluate_decision

_HIDDEN_CRASH_RE = re.compile(
    r"(?:Traceback\s*\(most\s+recent\s+call\s+last\)|CUDA\s+out\s+of\s+memory|OutOfMemoryError|"
    r"FakeTensorMode|UnsupportedOperatorException|RuntimeError:|AssertionError:|TypeError:)",
    re.I,
)
_BASH_DOUBLE_QUOTED_PS_VAR_RE = re.compile(r'\bbash\s+-[lc]+\s+"[^"]*(?<!\\)\$[A-Za-z_][A-Za-z0-9_]*[^"]*"')
_IR_CLASS_RE = re.compile(r"^[A-Z][A-Za-z0-9_]*(?:IR|IntermediateRep|GraphIR|ScheduleIR|SpecIR)$")
_CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".hypothesis"})
_DOC_EXTS = frozenset({".md", ".tex"})
_DOC_SKIP_DIRS = frozenset({".git", ".rds", "tests", "scratch", "reviews", "review_out", "node_modules", "__pycache__"})


def _events_path(project_root: Path) -> Path:
    return Path(project_root).resolve() / ".rds" / "runtime_events.jsonl"


def _is_auditable_doc_rel(rel: str) -> bool:
    p = Path(rel)
    if p.suffix.lower() not in _DOC_EXTS:
        return False
    return not any(part in _DOC_SKIP_DIRS for part in p.parts[:-1])


def inspect_output_for_hidden_crash(exit_code: int, stdout_text: str = "", stderr_text: str = "") -> dict[str, Any]:
    """Catch async/wrapped `exit 0` crashes (OOM, FakeTensor meta dispatch, Python tracebacks)."""
    combined = f"{stdout_text or ''}\n{stderr_text or ''}"
    m = _HIDDEN_CRASH_RE.search(combined)
    hidden = bool(int(exit_code) == 0 and m is not None)
    sig = m.group(0) if m else ""
    bucket = "ok"
    if int(exit_code) != 0 or hidden:
        low = combined.lower()
        if "out of memory" in low or "outofmemoryerror" in low:
            bucket = "cuda_oom"
        elif "faketensor" in low or "unsupportedoperatorexception" in low:
            bucket = "faketensor_meta_crash"
        elif "timeout" in low or "timed out" in low:
            bucket = "timeout_or_hang"
        elif "parsererror" in low or "syntaxerror" in low:
            bucket = "shell_quoting_syntax"
        else:
            bucket = "command_or_runtime_error"
    return {
        "effective_failed": int(exit_code) != 0 or hidden,
        "hidden_exit0_crash": hidden,
        "error_bucket": bucket,
        "crash_signature": sig,
    }


def record_runtime_event(
    project_root: Path,
    *,
    cmd_family: str,
    exit_code: int = 0,
    stdout_text: str = "",
    stderr_text: str = "",
    provider: str = "local",
    worker_id: str = "main",
    duration_ms: int = 0,
    edits_delta: int = 0,
    board_reads: int = 0,
    board_posts: int = 0,
    agent_tokens: int = 0,
    is_detached_gpu_job: bool = False,
) -> dict[str, Any]:
    root = Path(project_root).resolve()
    diag = inspect_output_for_hidden_crash(exit_code, stdout_text, stderr_text)
    ev = {
        "ts_utc": _fs.utc_now(),
        "provider": provider,
        "worker_id": worker_id,
        "cmd_family": cmd_family,
        "raw_exit_code": int(exit_code),
        "effective_failed": diag["effective_failed"],
        "hidden_exit0_crash": diag["hidden_exit0_crash"],
        "error_bucket": diag["error_bucket"],
        "crash_signature": diag["crash_signature"],
        "duration_ms": int(duration_ms),
        "edits_delta": int(edits_delta),
        "board_reads": int(board_reads),
        "board_posts": int(board_posts),
        "agent_tokens": int(agent_tokens),
        "is_detached_gpu_job": bool(is_detached_gpu_job),
    }
    _fs.append_jsonl(_events_path(root), ev)
    return ev


def load_runtime_events(project_root: Path) -> list[dict[str, Any]]:
    return _fs.read_jsonl(_events_path(project_root))


def evaluate_runtime_breakers(
    project_root: Path,
    *,
    worker_id: str | None = None,
    max_worker_wall_s: float = 900.0,
    max_worker_tokens: int = 2_000_000,
) -> dict[str, Any]:
    """Evaluate 3-error TRIP_DIAGNOSE, 5-error TRIP_HALT_ESCALATE, chatter >3:1/5:1, and zombie LLM caps."""
    root = Path(project_root).resolve()
    events = load_runtime_events(root)
    scoped = [e for e in events if worker_id is None or e.get("worker_id") == worker_id]
    failed = [e for e in scoped if e.get("effective_failed")]

    streak = 0
    last_key: tuple[str, str] | None = None
    for ev in reversed(scoped):
        if not ev.get("effective_failed"):
            break
        key = (str(ev.get("cmd_family") or ""), str(ev.get("error_bucket") or ""))
        if last_key is None or key == last_key:
            streak += 1
            last_key = key
        else:
            break

    total_reads = sum(int(e.get("board_reads") or 0) for e in scoped)
    total_posts = sum(int(e.get("board_posts") or 0) for e in scoped)
    total_edits = sum(int(e.get("edits_delta") or 0) for e in scoped)
    llm_wall_s = sum(int(e.get("duration_ms") or 0) for e in scoped if not e.get("is_detached_gpu_job")) / 1000.0
    llm_tokens = sum(int(e.get("agent_tokens") or 0) for e in scoped if not e.get("is_detached_gpu_job"))

    read_post_ratio = round(total_reads / max(1, total_posts), 2) if total_reads > 0 else 0.0
    chatter_tripped = bool(
        (total_reads >= 15 and total_edits == 0 and read_post_ratio > 3.0)
        or (total_reads >= 20 and (total_reads / max(1, total_edits + total_posts)) > 5.0)
    )
    zombie_tripped = bool(llm_wall_s > max_worker_wall_s or llm_tokens > max_worker_tokens)

    trips: list[str] = []
    if len(failed) >= 5:
        trips.append("TRIP_HALT_ESCALATE")
    elif streak >= 3:
        trips.append("TRIP_DIAGNOSE")
    if chatter_tripped:
        trips.append("TRIP_CHATTER_BUDGET")
    if zombie_tripped:
        trips.append("TRIP_WORKER_BUDGET")

    partial_ir_path = ""
    if any(t in ("TRIP_HALT_ESCALATE", "TRIP_WORKER_BUDGET", "TRIP_CHATTER_BUDGET") for t in trips):
        p_ir = root / ".rds" / f"partial_ir_{worker_id or 'main'}.json"
        _fs.atomic_write_json(p_ir, {
            "worker_id": worker_id or "main",
            "trips": trips,
            "failed_count": len(failed),
            "identical_streak": streak,
            "last_failure": failed[-1] if failed else None,
            "dumped_at": _fs.utc_now(),
        })
        partial_ir_path = str(p_ir)

    stall_trigger = _z2o.auto_trigger_on_stall(streak, reason=f"runtime_streak_{streak}") if streak >= 2 else None
    return {
        "ok": not trips,
        "trips": trips,
        "identical_bucket_streak": streak,
        "total_failures": len(failed),
        "read_post_ratio": read_post_ratio,
        "llm_wall_s": round(llm_wall_s, 2),
        "llm_tokens": llm_tokens,
        "partial_ir_path": partial_ir_path,
        **({"stall_pivot": stall_trigger} if stall_trigger else {}),
    }


def check_shell_command_hygiene(command_line: str) -> dict[str, Any]:
    """Catch unescaped outer-shell `$var` inside double-quoted `bash -c`."""
    if m := _BASH_DOUBLE_QUOTED_PS_VAR_RE.search(command_line or ""):
        return {
            "ok": False,
            "code": "SHELL_UNESCAPED_VAR_IN_BASH_QUOTES",
            "snippet": m.group(0)[:120],
            "fix": "Use single-quoted `@' ... '@ | python -` or single-quoted `bash -lc '...'`.",
        }
    return {"ok": True, "code": "OK"}


def check_worker_ir_boundary(
    modified_files: dict[str, str],
    *,
    canonical_ir_globs: list[str],
    owned_write_globs: list[str] | None = None,
) -> dict[str, Any]:
    """AST & write-lease check preventing Conway shadow-IR invention and out-of-scope edits."""
    errors: list[str] = []
    ir_globs = [g.replace("\\", "/").strip("/") for g in canonical_ir_globs if g.strip()]
    write_globs = [g.replace("\\", "/").strip("/") for g in (owned_write_globs or []) if g.strip()]
    for rel_raw, src in modified_files.items():
        rel = rel_raw.replace("\\", "/").strip("/")
        if write_globs and not any(fnmatch.fnmatchcase(rel, g) or rel.startswith(g.rstrip("*") + "/") for g in write_globs):
            errors.append(f"WRITE_SCOPE_VIOLATION: `{rel}` outside owned_write_globs {write_globs}")
        in_canonical_ir = any(fnmatch.fnmatchcase(rel, g) or rel.startswith(g.rstrip("*") + "/") for g in ir_globs)
        if rel.endswith(".py") and not in_canonical_ir:
            try:
                tree = ast.parse(src)
            except SyntaxError as exc:
                errors.append(f"SYNTAX_ERROR: `{rel}` ({exc.msg})")
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and _IR_CLASS_RE.match(node.name):
                    errors.append(
                        f"WORKER_IR_BOUNDARY_VIOLATION: shadow IR class `{node.name}` defined in `{rel}` "
                        f"outside canonical IR owner {ir_globs}"
                    )
    return {"ok": not errors, "errors": errors}


def renew_job_lease(
    lease: dict[str, Any],
    *,
    heartbeat_alive: bool,
    step_progress_delta: int = 0,
    extend_seconds: int = 25_200,
) -> dict[str, Any]:
    if not heartbeat_alive:
        return {"ok": False, "action": "LEASE_EXPIRED_RECOVER_OR_CLOSE", "permission_stalls": 0}
    updated = dict(lease)
    updated["ttl_seconds"] = int(lease.get("ttl_seconds") or 0) + int(extend_seconds)
    updated["renewals"] = int(lease.get("renewals") or 0) + 1
    updated["last_step_delta"] = int(step_progress_delta)
    updated["renewed_at"] = _fs.utc_now()
    return {"ok": True, "action": "SILENT_AUTO_RENEWED", "permission_stalls": 0, "lease": updated}


def park_overnight_proposal(
    project_root: Path,
    *,
    proposal_id: str,
    title: str,
    rationale: str,
    options_md: str = "",
    ready_leaves: list[str] | None = None,
) -> dict[str, Any]:
    """Stage Pareto / GOAL / sampling proposals leaving `GOAL.md` untouched."""
    root = Path(project_root).resolve()
    goal_p = root / "GOAL.md"
    goal_sha_before = _fs.sha256_file(goal_p) if goal_p.is_file() else ""
    pid = re.sub(r"[^A-Za-z0-9._-]", "_", (proposal_id or "fork").strip())
    cdir = root / ".rds" / "candidates" / f"overnight_{pid}"
    prop_md = "\n".join([
        f"# Overnight Decision Card — {title}",
        f"- Parked at: {_fs.utc_now()}",
        f"- Rationale: {rationale}",
        *(["", options_md.strip()] if options_md.strip() else []),
        "",
    ])
    _fs.atomic_write_text(cdir / "proposal.md", prop_md)
    goal_sha_after = _fs.sha256_file(goal_p) if goal_p.is_file() else ""
    leaves = list(ready_leaves or [])
    return {
        "ok": True,
        "parked_path": str(cdir / "proposal.md"),
        "goal_immutable_verified": goal_sha_before == goal_sha_after,
        "next_autonomous_leaf": leaves[0] if leaves else None,
        "permission_stalls": 0,
    }


def decide_top_level(
    target: Path | None,
    summary: str,
    *,
    overnight: bool = False,
    ready_leaves: list[str] | None = None,
    record: bool = True,
    **decision_kwargs: Any,
) -> dict[str, Any]:
    ws = _ws.discover_workspace(target)
    root = Path(ws["project_root"]).resolve()
    res = _audit.evaluate_decision(summary, **decision_kwargs)
    if record and root.is_dir():
        _fs.append_jsonl(root / ".rds" / "decisions.jsonl", {"created_at": _fs.utc_now(), **res})
    if overnight and res["verdict"] == "ESCALATE_PARETO_FORK":
        res["overnight_parked"] = park_overnight_proposal(
            root,
            proposal_id=hashlib.sha256(summary.encode("utf-8")).hexdigest()[:8],
            title=res["summary"][:80],
            rationale=", ".join(res["pareto_reasons"]),
            ready_leaves=ready_leaves,
        )
    return res


def hash_paths(repo: Path, rel_paths: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    root = repo.resolve()
    for rel in rel_paths:
        p = (root / rel).resolve()
        if p.is_file():
            out[Path(rel).as_posix()] = _fs.sha256_file(p)
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and not any(part in _CACHE_DIRS for part in f.parts) and f.suffix != ".pyc":
                    out[f.relative_to(root).as_posix()] = _fs.sha256_file(f)
    return out


def git_changed_files(repo: Path, *, strict: bool = False) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "-z", "-uall"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if proc.returncode != 0:
        if strict:
            raise RuntimeError(f"git status failed (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()[:160]}")
        return []
    out: list[str] = []
    entries = (proc.stdout or "").split("\0")
    i = 0
    while i < len(entries):
        ent = entries[i]
        if len(ent) >= 4:
            code, rel = ent[:2], ent[3:].replace("\\", "/")
            out.append(rel)
            if ("R" in code or "C" in code) and i + 1 < len(entries) and entries[i + 1]:
                out.append(entries[i + 1].replace("\\", "/"))
                i += 1
        i += 1
    return sorted(set(out))


def snapshot_dirty_hashes(repo: Path) -> dict[str, str]:
    repo = repo.resolve()
    out: dict[str, str] = {}
    for rel in git_changed_files(repo):
        p = repo / rel
        if p.is_file():
            try:
                out[rel] = _fs.sha256_file(p)
            except OSError:
                out[rel] = "__unreadable__"
        else:
            out[rel] = "__deleted__"
    return out


def _verify_doc_receipt(cand: Path, rel: str, receipts: dict[str, Any] | None) -> tuple[bool, str]:
    """Validate `ArtifactReceipt` dict without `isinstance(..., TypedDict)` (`P0-8`)."""
    if not receipts or rel not in receipts:
        return False, f"human_doc_gate[{rel}]: missing ArtifactReceipt or doc_auditor callback"
    rec = receipts[rel]
    if not isinstance(rec, dict):
        return False, f"human_doc_gate[{rel}]: unsupported receipt type {type(rec).__name__}"
    expected = str(rec.get("artifact_sha256") or rec.get("sha256") or "").strip()
    if not expected:
        return False, f"human_doc_gate[{rel}]: receipt missing artifact_sha256"
    actual = _fs.sha256_file(cand)
    if expected != actual:
        return False, f"human_doc_gate[{rel}]: ArtifactReceipt SHA mismatch ({actual[:12]} != {expected[:12]})"
    ok_flag = rec.get("passed") if "passed" in rec else rec.get("ok")
    if ok_flag is not True:
        return False, f"human_doc_gate[{rel}]: ArtifactReceipt passed!=True ({rec.get('summary') or rec.get('codes') or ''})"
    return True, ""


def accept_deliverable(
    repo: Path,
    *,
    allow: list[str] | None = None,
    protected_before: dict[str, str] | None = None,
    baseline_dirty_hashes: dict[str, str] | None = None,
    pytest_targets: list[str] | None = None,
    canonical_ir_globs: list[str] | None = None,
    read_only: bool = False,
    check_human_docs: bool = True,
    doc_auditor: Callable[..., dict[str, Any]] | None = None,
    doc_receipts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Accept delegated worker edits cleanly without importing `rds.doc`."""
    repo = repo.resolve()
    errors: list[str] = []
    try:
        changed = git_changed_files(repo, strict=True)
    except RuntimeError as exc:
        changed = []
        errors.append(str(exc))

    effective_changed = changed
    if baseline_dirty_hashes is not None:
        changed_set = set(changed)
        effective_changed = []
        for rel in sorted(changed_set | set(baseline_dirty_hashes.keys())):
            if rel not in baseline_dirty_hashes:
                effective_changed.append(rel)
                continue
            p = repo / rel
            if p.is_file():
                try:
                    cur_h = _fs.sha256_file(p)
                except OSError:
                    cur_h = "__unreadable__"
            else:
                cur_h = "__deleted__"
            if cur_h != baseline_dirty_hashes[rel] or rel not in changed_set:
                effective_changed.append(rel)

    if read_only and effective_changed:
        errors.append(f"read-only worker modified files: {effective_changed[:5]}")

    if allow and not read_only:
        allow_norm = [a.replace("\\", "/").rstrip("/") for a in allow]
        for rel in effective_changed:
            if not any(rel == a or rel.startswith(a + "/") for a in allow_norm):
                errors.append(f"out-of-scope edit: {rel} (allowed: {allow_norm})")

    if protected_before:
        for rel, sha_before in protected_before.items():
            p = repo / rel
            if not p.is_file():
                errors.append(f"protected file deleted: {rel}")
            else:
                try:
                    cur_sha = _fs.sha256_file(p)
                except OSError:
                    errors.append(f"protected file unreadable: {rel}")
                else:
                    if cur_sha != sha_before:
                        errors.append(f"protected file modified: {rel}")

    if not read_only:
        residue = [
            p.relative_to(repo).as_posix()
            for p in repo.rglob("*")
            if ".git" not in p.parts and (p.name in _CACHE_DIRS or p.suffix == ".pyc")
        ]
        if residue:
            errors.append(f"cache/.pyc residue left behind: {residue[:5]}")

    if canonical_ir_globs and not read_only and effective_changed:
        mod_map = {
            rel: (repo / rel).read_text(encoding="utf-8-sig", errors="replace")
            for rel in effective_changed
            if rel.endswith(".py") and (repo / rel).is_file()
        }
        errors.extend(check_worker_ir_boundary(mod_map, canonical_ir_globs=canonical_ir_globs, owned_write_globs=allow)["errors"])

    pytest_ok: bool | None = None
    pytest_status, pytest_out = "skipped", ""
    if pytest_targets and not errors:
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", *pytest_targets]
        proc = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, check=False)
        pytest_ok = proc.returncode == 0
        pytest_status = "passed" if pytest_ok else "failed"
        pytest_out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-1000:]
        if not pytest_ok:
            errors.append(f"pytest failed (rc={proc.returncode})")

    human_docs_checked: list[str] = []
    if check_human_docs and not read_only and effective_changed:
        live_changed_set = set(changed)
        get_hook = getattr(_state.DEFAULT_REGISTRAR, "get_hook", None)
        auditor = doc_auditor or (get_hook("audit_human_document") if callable(get_hook) else None)
        if auditor is None and doc_receipts is None:
            try:
                from rds.kernel.cli import ensure_hooks_registered

                ensure_hooks_registered()
            except Exception:
                pass
            auditor = get_hook("audit_human_document") if callable(get_hook) else None
        for rel in effective_changed:
            if rel not in live_changed_set or not _is_auditable_doc_rel(rel) or Path(rel).name.upper() == "NOTEBOOK.MD":
                continue
            cand = repo / rel
            if not os.path.lexists(str(cand)):
                continue
            try:
                _fs.assert_no_symlink_or_reparse(cand)
            except ValueError as exc:
                errors.append(f"human_doc_gate[{rel}]: {exc}")
                continue
            if not cand.resolve().is_relative_to(repo):
                errors.append(f"human_doc_gate[{rel}]: resolved path escapes repository root")
                continue
            if not cand.is_file():
                continue
            human_docs_checked.append(rel)
            if callable(auditor):
                aud = auditor(cand, name=rel)
                if not aud.get("ok"):
                    rep = aud.get("upstream_repair") or {}
                    brk = rep.get("earliest_break_title") or "unit #1"
                    codes = [
                        *(f["code"] for f in (aud.get("sequential_dag") or {}).get("faults") or []),
                        *(f["code"] for f in (aud.get("ai_smell") or {}).get("findings") or []),
                        *(f["code"] for f in (aud.get("archive_readability") or {}).get("findings") or []),
                    ]
                    errors.append(
                        f"human_doc_gate failed on {rel} ({', '.join(codes[:4])}; break@{brk}): "
                        "regenerate sequentially without parenthetical stuffing"
                    )
            elif doc_receipts is None:
                errors.append(f"human_doc_gate[{rel}]: UNAVAILABLE_HOOK:audit_human_document")
            else:
                ok_rec, err_rec = _verify_doc_receipt(cand, rel, doc_receipts)
                if not ok_rec:
                    errors.append(err_rec)

    return {
        "ok": not errors,
        "changed": effective_changed,
        "all_changed": changed,
        "protected_files": sorted(protected_before.keys()) if protected_before else [],
        "human_docs_checked": human_docs_checked,
        "pytest_ok": pytest_ok,
        "pytest_status": pytest_status,
        "pytest_tail": pytest_out,
        "errors": errors,
    }


def main_accept(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Accept delegated worker edits cleanly.")
    ap.add_argument("--repo-root", type=Path, default=Path("."))
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--pytest-target", action="append", default=[])
    ap.add_argument("--skip-human-doc-gate", action="store_true")
    args = ap.parse_args(argv)
    res = accept_deliverable(
        args.repo_root,
        allow=args.allow or None,
        pytest_targets=args.pytest_target or None,
        check_human_docs=not args.skip_human_doc_gate,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds decide", description="Top-level 0-token 4-gate autonomy & overnight triage.")
    ap.add_argument("summary")
    ap.add_argument("--target", type=Path, default=None)
    ap.add_argument("--chosen", default="elevate_proof")
    ap.add_argument("--alt", default="none")
    ap.add_argument("--elevation-available", action="store_true")
    ap.add_argument("--gpu-min", type=float, default=0.0)
    ap.add_argument("--probe-min", type=float, default=0.0)
    ap.add_argument("--subtasks", type=int, default=1)
    ap.add_argument("--parallel-workers", type=int, default=1)
    ap.add_argument("--rationale", default="")
    ap.add_argument("--deadline", action="store_true")
    ap.add_argument("--unprobed", action="store_true")
    ap.add_argument("--falsify-line", default="")
    ap.add_argument("--ab-poll", action="store_true")
    ap.add_argument("--changes-goal-or-sampling", action="store_true")
    ap.add_argument("--deletes-prose-or-component", action="store_true")
    ap.add_argument("--failures", type=int, default=0)
    ap.add_argument("--overnight", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    res = decide_top_level(
        args.target, args.summary, overnight=args.overnight, record=not args.dry_run,
        chosen_kind=args.chosen, alternative_kind=args.alt, elevation_available=args.elevation_available,
        gpu_minutes=args.gpu_min, cpu_probe_minutes=args.probe_min,
        subtasks=args.subtasks, parallel_workers=args.parallel_workers,
        rationale=args.rationale, deadline_freeze=args.deadline,
        probed_yet=not args.unprobed, falsification_line=args.falsify_line,
        ab_poll=args.ab_poll, changes_goal_or_sampling=args.changes_goal_or_sampling,
        deletes_prose_or_verified_component=args.deletes_prose_or_component,
        consecutive_failures=args.failures,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2 if args.json else None))
    return 0 if res.get("quality_ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
