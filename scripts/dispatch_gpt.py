"""Slim Codex worker dispatcher with automatic Scientific Taste injection and protected-SHA acceptance."""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
RG_SCRIPTS = REPO_ROOT / "skills" / "research-gate" / "scripts"
for _p in (str(SCRIPTS_DIR), str(RG_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import accept_worker_deliverable as awd  # noqa: E402
import rds_frontier_align  # noqa: E402
import rds_fs_util  # noqa: E402
import rds_profile  # noqa: E402
import rds_swarm_runtime  # noqa: E402
import rds_taste  # noqa: E402
import rds_tier_scaffold as _tier  # noqa: E402

_REAL_SUBPROCESS_RUN = subprocess.run
DEFAULT_CONTEXT_FILE_CAP = 200_000
DEFAULT_CONTEXT_TOTAL_CAP = 480_000
_RANGE_RE = re.compile(r"^(.*):(-?\d+)-(-?\d+)$")


def _resolve_default_worker_model(sandbox: str) -> str:
    """Route read-only deep analysis to research/frontier/reviewer workers; keep write jobs on engineering-worker."""
    if sandbox != "read-only":
        return rds_profile.role_model("engineering-worker")
    prof = rds_profile.load_profile()
    if prof.get("quota_routing") is True and isinstance(prof.get("quota_pools"), dict) and prof["quota_pools"]:
        chosen = rds_profile.role_model("research-worker")
        if chosen and not rds_profile.is_unmapped_role(chosen):
            return chosen
    models_map = prof.get("models") if isinstance(prof.get("models"), dict) else {}
    for role in ("research-worker", "frontier-worker", "independent-reviewer", "engineering-worker"):
        if models_map.get(role):
            chosen = rds_profile.role_model(role)
            if chosen and not rds_profile.is_unmapped_role(chosen):
                return chosen
    return rds_profile.role_model("engineering-worker")


def _append_ledger(ledger: Path | None, record: dict) -> None:
    if ledger is None:
        return
    ledger.parent.mkdir(parents=True, exist_ok=True)
    record.setdefault("context_truncations", [])
    with ledger.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _error_result(
    *,
    task_id: str,
    model: str,
    requested_model: str,
    sandbox: str,
    returncode: int,
    msg: str,
    timeout: float | int,
    idle_timeout: Any,
    context_truncations: list[dict] | None = None,
    preexisting_dirty: list[str] | None = None,
    changed: list[str] | None = None,
    actual_model: str | None = None,
    policy_override: dict[str, Any] | None = None,
    ledger: Path | None = None,
) -> dict:
    actual = actual_model or model
    meter = _tier.compute_usage_meter(actual, None, elapsed_sec=0.0)
    policy = policy_override or _tier.build_asymmetric_policy(actual, sandbox=sandbox)
    result = {
        "ok": False,
        "task_id": task_id,
        "model": actual,
        "model_tier": policy["tier"],
        "scaffolding_policy": policy,
        "requested_model": requested_model,
        "actual_model": actual,
        "sandbox": sandbox,
        "returncode": returncode,
        "reply": "",
        "out_path": "",
        "stderr": msg,
        "usage_meter": meter,
        "usage_meter_line": _tier.format_usage_meter_line(meter),
        "gate": {
            "ok": False,
            "changed": changed or [],
            "protected_files": [],
            "pytest_ok": None,
            "pytest_status": "skipped",
            "pytest_tail": "",
            "errors": [msg],
        },
        "verify_ok": None,
        "verify_status": "skipped",
        "verify_tail": "",
        "timeout": timeout,
        "idle_timeout": None if idle_timeout is rds_profile.rds_exec.UNSET_IDLE_TIMEOUT else idle_timeout,
        "timed_out_reason": "",
        "preexisting_dirty": preexisting_dirty or [],
        "context_truncations": list(context_truncations or []),
        "timestamp": _dt.datetime.now().isoformat(timespec="seconds"),
    }
    _append_ledger(ledger, {k: v for k, v in result.items() if k != "reply"})
    return result


def _split_range_token(raw: str) -> tuple[str, int | None, int | None, bool]:
    m = _RANGE_RE.match(raw)
    if m:
        return m.group(1), int(m.group(2)), int(m.group(3)), True
    return raw, None, None, False


def _resolve_context_candidate(
    repo_res: Path, raw: str
) -> tuple[Path | None, int | None, int | None, str | None, bool]:
    try:
        literal = Path(raw)
        cand = literal if literal.is_absolute() else repo_res / literal
        if cand.is_file():
            return cand.resolve(), None, None, None, False
        base, start, end, has_range = _split_range_token(raw)
        if has_range:
            if start is None or end is None or start < 1 or end < start:
                return None, start, end, f"invalid line range: {raw}", False
            bp = Path(base)
            cand = bp if bp.is_absolute() else repo_res / bp
            if not cand.is_file():
                return None, start, end, None, True
            return cand.resolve(), start, end, None, False
        head, sep, suffix = raw.rpartition(":")
        if sep and head and suffix and "/" not in suffix and "\\" not in suffix and "-" in suffix:
            hp = Path(head)
            cand = hp if hp.is_absolute() else repo_res / hp
            if cand.is_file():
                return None, None, None, f"malformed line range: {raw}", False
        return None, None, None, None, True
    except (OSError, RuntimeError, ValueError) as exc:
        return None, None, None, f"cannot resolve context path {raw}: {exc}", False


def resolve_context_tokens(repo: Path, raw_tokens: list[str]) -> list[str]:
    """Resolve raw --context tokens: whole token (with optional :start-end) wins before comma splitting."""
    if not raw_tokens:
        return []
    try:
        repo_res = Path(repo).resolve()
    except (OSError, RuntimeError, ValueError):
        repo_res = Path(repo)
    resolved: list[str] = []
    for raw_tok in raw_tokens:
        raw = str(raw_tok).strip()
        if not raw:
            continue
        _, _, _, err, is_missing = _resolve_context_candidate(repo_res, raw)
        if err or not is_missing:
            resolved.append(raw)
        elif "," in raw:
            resolved.extend(part.strip() for part in raw.split(",") if part.strip())
        else:
            resolved.append(raw)
    return resolved


def _pack_context_files(
    repo: Path,
    context_files: list[Path | str] | None,
    *,
    per_file_cap: int = DEFAULT_CONTEXT_FILE_CAP,
    total_cap: int = DEFAULT_CONTEXT_TOTAL_CAP,
    truncations_out: list[dict] | None = None,
    invalid_out: list[str] | None = None,
) -> tuple[str, list[str]]:
    """Inline requested files with content-only char accounting (excluding headers/footers and truncation markers)."""
    truncations = truncations_out if truncations_out is not None else []
    invalid = invalid_out if invalid_out is not None else []
    if not context_files:
        return "", []
    if per_file_cap < 0 or total_cap < 0:
        invalid.append(f"negative context cap(s): per_file_cap={per_file_cap}, total_cap={total_cap}")
        return "", []
    try:
        repo_res = repo.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        invalid.append(f"cannot resolve repo {repo}: {exc}")
        return "", []
    blocks: list[str] = []
    missing: list[str] = []
    used = 0
    for raw_p in context_files:
        raw = str(raw_p)
        cand_res, start, end, err, is_missing = _resolve_context_candidate(repo_res, raw)
        if err:
            invalid.append(err)
            continue
        if is_missing or cand_res is None:
            missing.append(raw)
            continue
        try:
            label = (
                cand_res.relative_to(repo_res).as_posix()
                if cand_res.is_relative_to(repo_res)
                else f"[external:{cand_res.name}]"
            )
            if start is not None and end is not None:
                label = f"{label}:{start}-{end}"
            raw_bytes = cand_res.read_bytes()
        except (OSError, RuntimeError, ValueError) as exc:
            invalid.append(f"cannot read context file {raw}: {exc}")
            continue
        if b"\x00" in raw_bytes:
            invalid.append(f"binary context file contains NUL byte: {label}")
            continue
        try:
            txt = raw_bytes.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError as exc:
            invalid.append(f"context file is not valid UTF-8: {label}: {exc}")
            continue
        if start is not None and end is not None:
            lines = txt.splitlines(keepends=True)
            if not lines:
                invalid.append(f"cannot slice empty context file: {label}")
                continue
            if start < 1 or end < start or end > len(lines):
                invalid.append(f"line range out of bounds: {label} (file has {len(lines)} lines)")
                continue
            txt = "".join(lines[start - 1 : end])
        orig_chars = len(txt)
        content = txt
        reason: str | None = None
        if per_file_cap > 0 and len(content) > per_file_cap:
            content = content[:per_file_cap]
            reason = "per_file_cap"
        if total_cap > 0:
            rem = max(0, total_cap - used)
            if len(content) > rem:
                if rem == 0:
                    content = ""
                    reason = "omitted_total_cap"
                    blocks.append(f"=== FILE OMITTED (total context cap {total_cap} chars reached): {label} ===")
                else:
                    content = content[:rem]
                    reason = "total_cap"
        if reason is not None:
            truncations.append({"path": str(label), "kept_chars": len(content), "orig_chars": orig_chars, "reason": reason})
        used += len(content)
        if reason == "omitted_total_cap":
            continue
        body = content
        if reason == "per_file_cap":
            body += f"\n... [TRUNCATED at {per_file_cap} chars]"
        elif reason == "total_cap":
            body += "\n... [TRUNCATED by total context cap]"
        blocks.append(f"=== FILE: {label} ===\n{body.rstrip()}\n=== END FILE: {label} ===")
    return "\n\n".join(blocks), missing


def dispatch_worker(
    *,
    repo: Path,
    task_id: str,
    prompt: str,
    model: str = "",
    effort: str = "high",
    fast: bool | None = None,
    sandbox: str = "read-only",
    allow: list[str] | None = None,
    protect: list[str] | None = None,
    context_files: list[Path | str] | None = None,
    pure_reasoning: bool = False,
    per_file_cap: int = DEFAULT_CONTEXT_FILE_CAP,
    total_cap: int = DEFAULT_CONTEXT_TOTAL_CAP,
    strict_context: bool = False,
    enforce_tier_guardrails: bool = False,
    pytest_targets: list[str] | None = None,
    verify_cmd: str = "",
    timeout: float | int = rds_profile.DEFAULT_EXEC_TIMEOUT,
    idle_timeout: Any = rds_profile.rds_exec.UNSET_IDLE_TIMEOUT,
    allow_dirty: bool = False,
    out_path: Path | None = None,
    ledger: Path | None = None,
    runner=None,
) -> dict:
    eff_model = rds_profile.role_model(model) if model else _resolve_default_worker_model(sandbox)
    policy: dict[str, Any] | None = None
    truncations: list[dict] = []
    invalid_ctx: list[str] = []
    if per_file_cap < 0 or total_cap < 0:
        msg = f"context caps must be non-negative (0 disables a cap): per_file_cap={per_file_cap}, total_cap={total_cap}"
        return _error_result(
            task_id=task_id, model=eff_model, requested_model=eff_model, sandbox=sandbox,
            returncode=2, msg=msg, timeout=timeout, idle_timeout=idle_timeout,
            context_truncations=truncations, policy_override=policy, ledger=ledger,
        )
    if pure_reasoning and (sandbox != "read-only" or allow or verify_cmd):
        msg = "invalid mode combination: --pure requires read-only mode without --write/--allow/--verify-cmd"
        return _error_result(
            task_id=task_id, model=eff_model, requested_model=eff_model, sandbox=sandbox,
            returncode=2, msg=msg, timeout=timeout, idle_timeout=idle_timeout,
            context_truncations=truncations, policy_override=policy, ledger=ledger,
        )
    try:
        repo = repo.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        return _error_result(
            task_id=task_id, model=eff_model, requested_model=eff_model, sandbox=sandbox,
            returncode=2, msg=f"cannot resolve repo {repo}: {exc}", timeout=timeout,
            idle_timeout=idle_timeout, context_truncations=truncations, ledger=ledger,
        )
    packed_ctx, missing_ctx = _pack_context_files(
        repo, context_files, per_file_cap=per_file_cap, total_cap=total_cap,
        truncations_out=truncations, invalid_out=invalid_ctx,
    )
    if invalid_ctx:
        return _error_result(
            task_id=task_id, model=eff_model, requested_model=eff_model, sandbox=sandbox,
            returncode=2, msg=f"invalid --context input: {'; '.join(invalid_ctx)}", timeout=timeout,
            idle_timeout=idle_timeout, context_truncations=truncations, ledger=ledger,
        )
    if missing_ctx:
        return _error_result(
            task_id=task_id, model=eff_model, requested_model=eff_model, sandbox=sandbox,
            returncode=2, msg=f"explicit --context file(s) not found: {', '.join(missing_ctx)}", timeout=timeout,
            idle_timeout=idle_timeout, context_truncations=truncations, ledger=ledger,
        )
    if strict_context and truncations:
        details = ", ".join(f"{t['path']} ({t['kept_chars']}/{t['orig_chars']}, {t['reason']})" for t in truncations)
        return _error_result(
            task_id=task_id, model=eff_model, requested_model=eff_model, sandbox=sandbox,
            returncode=2, msg=f"strict context refused truncated file(s): {details}", timeout=timeout,
            idle_timeout=idle_timeout, context_truncations=truncations, ledger=ledger,
        )
    if sandbox != "read-only":
        win_kw_git = {"creationflags": rds_fs_util.WIN_NO_WINDOW} if os.name == "nt" else {}
        try:
            chk_git = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, **win_kw_git,
            )
        except OSError as exc:
            return _error_result(
                task_id=task_id, model=eff_model, requested_model=eff_model, sandbox=sandbox,
                returncode=2, msg=f"workspace-write refused (git unavailable): {exc}", timeout=timeout,
                idle_timeout=idle_timeout, context_truncations=truncations, ledger=ledger,
            )
        if chk_git.returncode != 0 or chk_git.stdout.strip().lower() != "true":
            msg = f"workspace-write refused on non-git directory (cannot audit modifications): {repo}"
            return _error_result(
                task_id=task_id, model=eff_model, requested_model=eff_model, sandbox=sandbox,
                returncode=2, msg=msg, timeout=timeout, idle_timeout=idle_timeout,
                context_truncations=truncations, ledger=ledger,
            )
    preexisting_dirty = [] if pure_reasoning else awd.git_changed_files(repo)
    baseline_dirty_hashes = (
        awd.snapshot_dirty_hashes(repo)
        if ((allow_dirty or sandbox == "read-only") and preexisting_dirty and not pure_reasoning)
        else None
    )
    if sandbox != "read-only" and not allow_dirty and preexisting_dirty:
        msg = (
            f"workspace-write refused on dirty tree (parallel session edits: {preexisting_dirty[:5]}). "
            "Use read-only mode, isolate a branch/worktree, commit/stash first, or pass --allow-dirty."
        )
        return _error_result(
            task_id=task_id, model=eff_model, requested_model=eff_model, sandbox=sandbox,
            returncode=2, msg=msg, timeout=timeout, idle_timeout=idle_timeout,
            context_truncations=truncations, preexisting_dirty=preexisting_dirty[:20],
            changed=preexisting_dirty, ledger=ledger,
        )

    eff_protect = list(protect or [])
    if sandbox != "read-only" and not pure_reasoning:
        allow_norm = [a.replace("\\", "/").strip("/") for a in (allow or []) if str(a).strip()]
        skip_dirs = {".git", "__pycache__", ".pytest_cache", ".hypothesis", ".venv", "venv", "node_modules", ".gate_cache"}
        for p in sorted(repo.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(repo).as_posix()
            parts = rel.split("/")
            if any(part in skip_dirs for part in parts):
                continue
            fname = parts[-1].lower()
            is_test_eval = (
                any(part in ("tests", "test", "eval") for part in parts[:-1])
                or fname.startswith("test_")
                or fname.endswith("_test.py")
                or fname == "conftest.py"
            )
            if not is_test_eval:
                continue
            explicitly_allowed = any(
                rel == a
                or (rel.startswith(a + "/") and any(seg in ("tests", "test", "eval") for seg in a.split("/")))
                for a in allow_norm
            )
            if not explicitly_allowed and rel not in eff_protect:
                eff_protect.append(rel)
    protected_before = {} if pure_reasoning else awd.hash_paths(repo, eff_protect)
    policy = _tier.build_asymmetric_policy(
        eff_model, sandbox=sandbox, write_enabled=(sandbox != "read-only"), verify_cmd=verify_cmd,
        pytest_targets=pytest_targets, protect=eff_protect, allow=allow, context_files=context_files,
        strict_context=strict_context,
    )
    if enforce_tier_guardrails and policy["advisories"]:
        msg = "worker-tier guardrails required: " + "; ".join(policy["advisories"])
        return _error_result(
            task_id=task_id, model=eff_model, requested_model=eff_model, sandbox=sandbox,
            returncode=2, msg=msg, timeout=timeout, idle_timeout=idle_timeout,
            context_truncations=truncations, policy_override=policy, ledger=ledger,
        )
    isolate_no_browse = (sandbox == "read-only") and (bool(pure_reasoning) or bool(context_files))
    if policy["tier"] == "frontier":
        taste = ""
        if isolate_no_browse:
            browse_rule = "Boundary (pure-reasoning): all inputs are inlined below. Do NOT invoke shell/file-browsing commands.\n\n"
        elif sandbox == "read-only":
            browse_rule = "Boundary (read-only): do not create or modify any repository file.\n\n"
        else:
            browse_rule = "Boundary (workspace-write): modify only allowed scope; protected files and verifier gates run on exit.\n\n"
    else:
        taste = "" if pure_reasoning else rds_taste.build_taste_block(query=prompt[:200], project_root=repo, compact=True, anchor_limit=2)
        if isolate_no_browse:
            browse_rule = (
                "Execution discipline (pure-reasoning / inlined context): ALL required equations, data, and source excerpts are inlined below. "
                "Do NOT invoke shell/file-browsing commands; reason directly from the provided material and deliver your complete analysis.\n\n"
            )
        elif sandbox == "read-only":
            browse_rule = (
                "Execution discipline (read-only analysis): NEVER create or modify any repository file. "
                "On Windows, bash/sh is POSIX (Git Bash): ALWAYS use `2>/dev/null` (NEVER write `2>nul` or `>nul`, "
                "which creates a literal `nul` file in the repo and fails verification). "
                "If raw JSON/CSV/log files are large, run read-only inline Python (`PYTHONDONTWRITEBYTECODE=1` with `-B`) "
                "via shell/bash to compute exact statistics and multi-variable correlations rather than guessing. "
                f'To recall prior sessions, decisions, or dead ends without re-indexing, run `obelisk --search "<query>" --no-refresh --limit 5 --project-path "{repo}"` '
                f'or `rds recall "<query>" --project "{repo}" --no-refresh --ai` '
                f'(and `rds recall failures --domain-only --project "{repo}" --no-refresh --ai` for failure history) '
                "via shell/bash when `obelisk` is installed. Otherwise keep repo inspection batched and concise.\n\n"
            )
        else:
            browse_rule = (
                "Execution discipline (workspace-write): On Windows, bash/sh is POSIX (Git Bash) — ALWAYS use `2>/dev/null` "
                "(NEVER write `2>nul` or `>nul`, which creates a literal `nul` file in the repo and fails scope verification).\n\n"
            )
    full_prompt = (f"{taste}\n\n" if taste else "") + browse_rule + prompt
    if packed_ctx:
        full_prompt += f"\n\n--- INLINED CONTEXT ---\n{packed_ctx}\n--- END CONTEXT ---"
    if allow:
        full_prompt += f"\n\nWrite scope (ONLY touch): {', '.join(allow)}"
    if eff_protect:
        full_prompt += f"\nProtected (DO NOT MODIFY): {', '.join(eff_protect)}"
    if verify_cmd and policy["tier"] == "frontier":
        full_prompt += f"\nKernel verifier (must pass): {verify_cmd}"

    backend = rds_profile.detect_provider_backend()
    eff_runner = runner if runner is not None else (None if subprocess.run is _REAL_SUBPROCESS_RUN else subprocess.run)
    timed_out_reason = ""
    safe_tid = re.sub(r"[^A-Za-z0-9._-]+", "_", str(task_id or "task")).strip("._-")[:48] or "task"
    with rds_profile.isolated_temp_dir(prefix=f"rds_disp_{safe_tid}_") as td:
        out_file = Path(td) / "reply.txt"
        run_cwd = repo
        if isolate_no_browse:
            run_cwd = Path(td) / "pure_ctx"
            run_cwd.mkdir(parents=True, exist_ok=True)
            (run_cwd / "AGENTS.md").write_text(
                "# Pure Reasoning Sandbox\n"
                "All equations, empirical tables, and code excerpts are already inlined in the prompt. "
                "Reason directly without running shell or directory-browsing commands.\n",
                encoding="utf-8",
            )
        cmd = rds_profile.build_codex_exec_cmd(
            cwd=run_cwd, model=eff_model, effort=effort, sandbox=sandbox, out_file=out_file,
            ephemeral=True, backend=backend, pure_reasoning=isolate_no_browse, fast=fast,
        )
        win_kw = {"creationflags": rds_fs_util.WIN_NO_WINDOW} if os.name == "nt" else {}
        actual_model = eff_model
        actual_backend = "pi" if rds_profile._is_pi_cmd(cmd) else backend
        t_exec_0 = time.perf_counter()
        reported_usage = None
        try:
            proc = rds_profile.run_agent_exec(
                cmd, prompt=full_prompt, cwd=run_cwd, model=eff_model, effort=effort, sandbox=sandbox,
                out_file=out_file, timeout=timeout, idle_timeout=idle_timeout, runner=eff_runner, backend=backend,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), **win_kw,
            )
            rc = proc.returncode
            actual_model = str(getattr(proc, "actual_model", "") or eff_model)
            actual_backend = str(getattr(proc, "backend", "") or backend)
            reported_usage = getattr(proc, "token_usage", None)
            reply = out_file.read_text(encoding="utf-8-sig", errors="replace") if out_file.is_file() else (proc.stdout or "")
            raw_err = (proc.stderr or "").strip()
            err_lines = [ln for ln in raw_err.splitlines() if "WARN " not in ln]
            stderr = ("\n".join(err_lines) if err_lines else raw_err)[-600:]
        except rds_profile.IdleTimeoutExpired as exc:
            rc, reply, stderr, timed_out_reason = 1, "", f"{type(exc).__name__}: {exc}", "idle_timeout"
        except subprocess.TimeoutExpired as exc:
            hint = (
                " | HINT: retry with --pure / --context <file> (eliminates repo file-browsing overhead) or --timeout 0"
                if (sandbox == "read-only" and not isolate_no_browse)
                else ""
            )
            rc, reply, stderr, timed_out_reason = 1, "", f"{type(exc).__name__}: {exc}{hint}", "wall_timeout"
        except OSError as exc:
            rc, reply, stderr = 1, "", f"{type(exc).__name__}: {exc}"
        exec_elapsed = time.perf_counter() - t_exec_0

    gate = (
        {"ok": True, "changed": [], "all_changed": [], "protected_files": [], "pytest_ok": None, "pytest_status": "skipped", "pytest_tail": "", "errors": []}
        if pure_reasoning
        else awd.accept_deliverable(
            repo,
            allow=allow if sandbox != "read-only" else None,
            protected_before=protected_before or None,
            baseline_dirty_hashes=baseline_dirty_hashes,
            pytest_targets=pytest_targets or None,
            read_only=(sandbox == "read-only"),
        )
    )
    verify_ok: bool | None = None
    verify_status = "skipped"
    verify_out = ""
    if verify_cmd and rc == 0 and gate["ok"]:
        if subprocess.run is _REAL_SUBPROCESS_RUN:
            ver = rds_swarm_runtime.run_verifier(verify_cmd, repo, timeout_sec=180)
            verify_ok = ver["status"] == "passed"
            verify_status = "timeout" if ver.get("error") == "VERIFIER_TIMEOUT" else ("passed" if verify_ok else "failed")
            verify_out = ((ver.get("stdout_tail") or "") + "\n" + (ver.get("stderr_tail") or "")).strip()[-800:]
        else:
            try:
                vproc = subprocess.run(
                    verify_cmd, cwd=repo, shell=True, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=180, check=False,
                )
                verify_ok = vproc.returncode == 0
                verify_status = "passed" if verify_ok else "failed"
                verify_out = ((vproc.stdout or "") + "\n" + (vproc.stderr or "")).strip()[-800:]
            except subprocess.TimeoutExpired as exc:
                verify_ok = False
                verify_status = "timeout"
                verify_out = f"TimeoutExpired: verify_cmd exceeded 180s ({exc})"[-800:]
            except OSError as exc:
                verify_ok = False
                verify_status = "failed"
                verify_out = f"{type(exc).__name__}: {exc}"[-800:]
        if verify_ok:
            post_gate = awd.accept_deliverable(
                repo, allow=(allow if sandbox != "read-only" else None), protected_before=protected_before or None,
                baseline_dirty_hashes=baseline_dirty_hashes, read_only=(sandbox == "read-only"),
            )
            if not post_gate["ok"]:
                gate = post_gate
    raw_idle_rep = rds_profile.rds_exec.effective_idle_timeout(
        eff_model, idle_timeout, timeout, explicit=(idle_timeout is not rds_profile.rds_exec.UNSET_IDLE_TIMEOUT), effort=effort
    )
    idle_report = int(raw_idle_rep) if isinstance(raw_idle_rep, float) and raw_idle_rep.is_integer() else raw_idle_rep
    ok = (rc == 0) and gate["ok"] and (verify_ok is not False)
    full_reply = reply.strip()
    if out_path is not None and full_reply:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(full_reply + "\n", encoding="utf-8")
    actual_policy = (
        policy
        if actual_model == eff_model
        else _tier.build_asymmetric_policy(
            actual_model, sandbox=sandbox, write_enabled=(sandbox != "read-only"), verify_cmd=verify_cmd,
            pytest_targets=pytest_targets, protect=eff_protect, allow=allow, context_files=context_files,
            strict_context=strict_context,
        )
    )
    if enforce_tier_guardrails and actual_policy["advisories"]:
        gate = dict(gate, ok=False, errors=[*(gate.get("errors") or []), *actual_policy["advisories"]])
        ok = False
    meter = _tier.compute_usage_meter(
        actual_model, reported_usage, elapsed_sec=exec_elapsed,
        estimated_prompt_chars=len(full_prompt), estimated_reply_chars=len(full_reply),
    )
    meter_line = _tier.format_usage_meter_line(meter)
    reply_cap = 24000 if sandbox == "read-only" else 4000
    result = {
        "ok": ok,
        "task_id": task_id,
        "model": actual_model,
        "model_tier": actual_policy["tier"],
        "scaffolding_policy": actual_policy,
        "requested_model": eff_model,
        "actual_model": actual_model,
        "sandbox": sandbox,
        "returncode": rc,
        "reply": full_reply[:reply_cap],
        "out_path": str(out_path) if out_path is not None else "",
        "stderr": stderr,
        "usage_meter": meter,
        "usage_meter_line": meter_line,
        "gate": gate,
        "verify_ok": verify_ok,
        "verify_status": verify_status,
        "verify_tail": verify_out,
        "timeout": timeout,
        "idle_timeout": idle_report,
        "timed_out_reason": timed_out_reason,
        "preexisting_dirty": preexisting_dirty[:20],
        "context_truncations": truncations,
        "timestamp": _dt.datetime.now().isoformat(timespec="seconds"),
    }
    _append_ledger(ledger, {k: v for k, v in result.items() if k != "reply"})
    rds_frontier_align.record_offload_event(
        "dispatch_read_only" if sandbox == "read-only" else "dispatch_write",
        actual_model,
        transport=actual_backend,
        meta={"ok": ok, "requested_model": eff_model},
    )
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Dispatch one isolated worker and independently verify workspace edits.")
    ap.add_argument("--repo", type=Path, default=Path("."))
    ap.add_argument("--task-id", default="task")
    ap.add_argument("--prompt-file", type=Path, default=None)
    ap.add_argument("--prompt", default="")
    ap.add_argument("--model", default="")
    ap.add_argument("--effort", default="high")
    fast_grp = ap.add_mutually_exclusive_group()
    fast_grp.add_argument("--fast", dest="fast", action="store_true", default=None, help="Enable Codex priority Fast Mode")
    fast_grp.add_argument("--no-fast", dest="fast", action="store_false", default=None, help="Disable Codex priority Fast Mode")
    ap.add_argument("--sandbox", choices=("read-only", "workspace-write"), default="workspace-write")
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--protect", action="append", default=[])
    ap.add_argument("--context", action="append", type=str, default=[], help="Inline file(s) (with optional :start-end line slice) into prompt and isolate worker")
    ap.add_argument("--max-context-file-chars", type=int, default=DEFAULT_CONTEXT_FILE_CAP, help="Per-file content cap in chars (0 disables)")
    ap.add_argument("--max-context-chars", type=int, default=DEFAULT_CONTEXT_TOTAL_CAP, help="Total content cap in chars (0 disables)")
    ap.add_argument("--strict-context", action="store_true", help="Fail with rc=2 before dispatch if any context file is truncated or omitted")
    ap.add_argument("--enforce-tier-guardrails", action="store_true", help="Fail closed with rc=2 if a worker-tier job omits verify/scope/strict-context guardrails")
    ap.add_argument(
        "--pure", "--no-browse", dest="pure", action="store_true",
        help="Run read-only worker in empty isolated dir with zero repo file browsing (fast pure math/analysis)",
    )
    ap.add_argument("--pytest-target", action="append", default=[])
    ap.add_argument("--verify-cmd", default="")
    ap.add_argument("--timeout", type=int, default=rds_profile.DEFAULT_EXEC_TIMEOUT, help="Optional hard wall-clock cap in seconds (default 0 = unlimited while streaming)")
    ap.add_argument("--idle-timeout", type=int, default=None, help="Streaming silence watchdog in seconds (default 900s for reasoning/high-effort, 300s otherwise; 0 = disabled)")
    ap.add_argument("--allow-dirty", action="store_true", help="Allow workspace-write on a pre-existing dirty git tree")
    ap.add_argument("--out", type=Path, default=None, help="Optional file path to save the full untruncated worker reply")
    ap.add_argument("--ledger", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    prompt = args.prompt_file.read_text(encoding="utf-8-sig") if args.prompt_file else args.prompt
    if not prompt.strip():
        ap.error("provide --prompt or --prompt-file")
    eff_idle = rds_profile.rds_exec.UNSET_IDLE_TIMEOUT if args.idle_timeout is None else args.idle_timeout
    res = dispatch_worker(
        repo=args.repo, task_id=args.task_id, prompt=prompt, model=args.model, effort=args.effort,
        fast=args.fast,
        sandbox=args.sandbox, allow=args.allow or None, protect=args.protect or None,
        context_files=args.context or None, pure_reasoning=bool(args.pure),
        per_file_cap=args.max_context_file_chars, total_cap=args.max_context_chars,
        strict_context=bool(args.strict_context),
        enforce_tier_guardrails=bool(args.enforce_tier_guardrails),
        pytest_targets=args.pytest_target or None, verify_cmd=args.verify_cmd,
        timeout=args.timeout, idle_timeout=eff_idle, allow_dirty=args.allow_dirty,
        out_path=args.out, ledger=args.ledger,
    )
    if res["returncode"] == 0 and res.get("context_truncations"):
        paths = ", ".join(str(item.get("path", "")) for item in res["context_truncations"])
        print(f"[WARN] context truncated: {paths}", file=sys.stderr)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"DISPATCH [{res['task_id']}] {'PASS' if res['ok'] else 'FAIL'} model={res['model']} tier={res.get('model_tier')} rc={res['returncode']}")
        if res.get("usage_meter_line"):
            print(f"  {res['usage_meter_line']}")
        if res["reply"]:
            print(res["reply"])
        if not res["ok"] and res.get("stderr"):
            print(f"  STDERR: {res['stderr']}", file=sys.stderr)
        for e in (res["gate"].get("errors") or []):
            print(f"  GATE_ERR: {e}", file=sys.stderr)
    return 0 if res["ok"] else (int(res["returncode"]) if res.get("returncode") else 1)


if __name__ == "__main__":
    raise SystemExit(main())
