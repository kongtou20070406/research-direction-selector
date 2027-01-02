"""One-shot isolated worker dispatcher (`dispatch_gpt` + `rds ask`) with tier routing, SHA locks, and auto-escalation."""

from __future__ import annotations

import argparse, contextlib, datetime as _dt, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

from rds.compute import exec as _exec, harness as _harness, harness_route as _route, metering as _metering, quota as _quota
from rds.kernel import fs as _fs, profile as _profile, state as _state, workspace as _workspace

_REAL_SUBPROCESS_RUN = subprocess.run
DEFAULT_CONTEXT_FILE_CAP = 200_000
DEFAULT_CONTEXT_TOTAL_CAP = 480_000
_WIN_CMDLINE_SAFE_CHARS = 7500
_RANGE_RE = re.compile(r"^(.*):(-?\d+)-(-?\d+)$")
_CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".hypothesis"})

# Top-down optional hooks registered by higher layers (rds.memory / rds.solve) to keep package DAG acyclic
_TASTE_PROVIDER: Callable[..., str] | None = None
_OFFLOAD_RECORDER: Callable[..., Any] | None = None
_DELIVERABLE_GATE: Callable[..., dict[str, Any]] | None = None


def register_taste_provider(fn: Callable[..., str] | None) -> None:
    global _TASTE_PROVIDER
    _TASTE_PROVIDER = fn


def register_offload_recorder(fn: Callable[..., Any] | None) -> None:
    global _OFFLOAD_RECORDER
    _OFFLOAD_RECORDER = fn


def register_deliverable_gate(fn: Callable[..., dict[str, Any]] | None) -> None:
    global _DELIVERABLE_GATE
    _DELIVERABLE_GATE = fn


def hash_paths(repo: Path, rel_paths: list[str]) -> dict[str, str]:
    out, repo_res = {}, repo.resolve()
    for rel in rel_paths:
        p = (repo_res / rel).resolve()
        if p.is_file():
            out[Path(rel).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and f.suffix != ".pyc" and not any(pt in _CACHE_DIRS for pt in f.parts):
                    out[f.relative_to(repo_res).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def _git_status_probe(repo: Path) -> tuple[list[str], bool, str | None]:
    """Return `(changed_files, is_git_repo, error_or_None)`; distinguishes non-git dir from real git probe failures."""
    win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain", "-z", "-uall"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, **win_kw,
        )
    except OSError as exc:
        return [], (repo / ".git").exists(), f"GIT_STATUS_FAILED: {type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        err_txt = (proc.stderr or proc.stdout or "").strip()
        if not (repo / ".git").exists() and "not a git repository" in err_txt.lower():
            return [], False, None
        return [], True, f"GIT_STATUS_FAILED (rc={proc.returncode}): {err_txt[:160]}"
    out, entries, i = [], (proc.stdout or "").split("\0"), 0
    while i < len(entries):
        if len(ent := entries[i]) >= 4:
            code, rel = ent[:2], ent[3:].replace("\\", "/")
            out.append(rel)
            if ("R" in code or "C" in code) and i + 1 < len(entries) and entries[i + 1]:
                out.append(entries[i + 1].replace("\\", "/"))
                i += 1
        i += 1
    return sorted(set(out)), True, None


def git_changed_files(repo: Path, *, strict: bool = False) -> list[str]:
    changed, _, err = _git_status_probe(repo)
    if err is not None:
        if strict:
            raise RuntimeError(err)
        return []
    return changed


def _validate_artifact_receipt(cand: Path, rel: str, rec: Any) -> tuple[bool, str]:
    """Validate an ArtifactReceipt mapping without `isinstance(..., TypedDict)`."""
    if not isinstance(rec, Mapping):
        return False, f"human_doc_gate[{rel}]: invalid ArtifactReceipt type ({type(rec).__name__})"
    if not str(rec.get("artifact_path") or "").strip():
        return False, f"human_doc_gate[{rel}]: missing artifact_path"
    if not str(rec.get("issued_by") or "").strip():
        return False, f"human_doc_gate[{rel}]: missing issued_by"
    sha_exp = str(rec.get("artifact_sha256") or rec.get("sha256") or "").strip()
    if not sha_exp or sha_exp != _fs.sha256_file(cand):
        return False, f"human_doc_gate[{rel}]: ArtifactReceipt SHA mismatch"
    has_p, has_o = ("passed" in rec), ("ok" in rec)
    if has_p and has_o and bool(rec["passed"]) != bool(rec["ok"]):
        return False, f"human_doc_gate[{rel}]: conflicting passed/ok fields"
    passed = bool(rec["passed"]) if has_p else bool(rec.get("ok"))
    if not passed:
        return False, f"human_doc_gate[{rel}]: ArtifactReceipt failed ({rec.get('errors') or rec.get('summary') or ''})"
    return True, ""


def _check_human_doc_edits(repo_res: Path, effective_changed: list[str], doc_receipts: Mapping[str, Any] | None) -> list[str]:
    cand_rels = [r for r in effective_changed if r.lower().endswith((".md", ".markdown", ".tex")) and not r.startswith((".rds/", "tests/", ".git/"))]
    if not cand_rels:
        return []
    auditor = _state.DEFAULT_REGISTRAR.get_hook("audit_human_document")
    is_auditable = _state.DEFAULT_REGISTRAR.get_hook("is_auditable_human_relpath")
    if auditor is None or is_auditable is None:
        with contextlib.suppress(Exception):
            from rds.kernel.cli import ensure_hooks_registered  # noqa: PLC0415

            ensure_hooks_registered()
        auditor = _state.DEFAULT_REGISTRAR.get_hook("audit_human_document")
        is_auditable = _state.DEFAULT_REGISTRAR.get_hook("is_auditable_human_relpath")
    if not callable(auditor) or not callable(is_auditable):
        return ["human_doc_gate: UNAVAILABLE_HOOK:audit_human_document"]
    errs: list[str] = []
    st = _state.load_state(repo_res)
    for rel in cand_rels:
        if callable(is_auditable) and not is_auditable(rel):
            continue
        cand = repo_res / rel
        if not cand.is_file():
            continue
        if doc_receipts and rel in doc_receipts:
            ok_r, msg_r = _validate_artifact_receipt(cand, rel, doc_receipts[rel])
            if not ok_r:
                errs.append(msg_r)
        elif callable(auditor):
            aud = auditor(cand, name=cand.name, state=st)
            if isinstance(aud, Mapping) and not bool(aud.get("ok", aud.get("passed", False))):
                detail = str((aud.get("blocking") or aud.get("errors") or ["failed"])[:2])
                errs.append(f"human_doc_gate[{rel}]: {detail}")
    return errs


def snapshot_dirty_hashes(repo: Path) -> dict[str, str]:
    repo_res, out = repo.resolve(), {}
    for rel in git_changed_files(repo_res):
        p = repo_res / rel
        if p.is_file():
            try:
                out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
            except OSError:
                out[rel] = "__unreadable__"
        else:
            out[rel] = "__deleted__"
    return out


def verify_workspace_gate(
    repo: Path, *, allow: list[str] | None = None, protected_before: dict[str, str] | None = None,
    baseline_dirty_hashes: dict[str, str] | None = None, pytest_targets: list[str] | None = None,
    read_only: bool = False, doc_receipts: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    gate_fn = _DELIVERABLE_GATE or _state.DEFAULT_REGISTRAR.get_hook("deliverable_gate")
    if gate_fn is not None:
        return gate_fn(
            repo, allow=allow, protected_before=protected_before, baseline_dirty_hashes=baseline_dirty_hashes,
            pytest_targets=pytest_targets, read_only=read_only,
        )
    repo_res, errors = repo.resolve(), []
    changed, _, git_err = _git_status_probe(repo_res)
    if git_err is not None:
        errors.append(git_err)

    effective_changed = changed
    if baseline_dirty_hashes is not None:
        changed_set, effective_changed = set(changed), []
        for rel in sorted(changed_set | set(baseline_dirty_hashes)):
            if rel not in baseline_dirty_hashes:
                effective_changed.append(rel)
                continue
            p = repo_res / rel
            cur_h = "__deleted__"
            if p.is_file():
                try:
                    cur_h = hashlib.sha256(p.read_bytes()).hexdigest()
                except OSError:
                    cur_h = "__unreadable__"
            if cur_h != baseline_dirty_hashes[rel] or rel not in changed_set:
                effective_changed.append(rel)

    if read_only and effective_changed:
        errors.append(f"read-only worker modified files: {effective_changed[:5]}")
    if allow and not read_only:
        allow_norm = [a.replace("\\", "/").rstrip("/") for a in allow]
        for rel in effective_changed:
            if not any(rel == a or rel.startswith(a + "/") for a in allow_norm):
                errors.append(f"out-of-scope edit: {rel} (allowed: {allow_norm})")
    for rel, sha_before in (protected_before or {}).items():
        p = repo_res / rel
        if not p.is_file():
            errors.append(f"protected file deleted: {rel}")
        else:
            try:
                if hashlib.sha256(p.read_bytes()).hexdigest() != sha_before:
                    errors.append(f"protected file modified: {rel}")
            except OSError:
                errors.append(f"protected file unreadable: {rel}")
    if not read_only:
        residue = [p.relative_to(repo_res).as_posix() for p in repo_res.rglob("*") if ".git" not in p.parts and (p.name in _CACHE_DIRS or p.suffix == ".pyc")]
        if residue:
            errors.append(f"cache/.pyc residue left behind: {residue[:5]}")
        if effective_changed and not errors:
            errors.extend(_check_human_doc_edits(repo_res, effective_changed, doc_receipts))

    pytest_ok, pytest_status, pytest_out = None, "skipped", ""
    if pytest_targets and not errors:
        cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", *pytest_targets]
        proc = subprocess.run(cmd, cwd=repo_res, capture_output=True, text=True, encoding="utf-8", errors="replace", env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), check=False)
        pytest_ok = proc.returncode == 0
        pytest_status = "passed" if pytest_ok else "failed"
        pytest_out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-1000:]
        if not pytest_ok:
            errors.append(f"pytest failed (rc={proc.returncode})")
    return {
        "ok": not errors, "changed": effective_changed, "all_changed": changed,
        "protected_files": sorted(protected_before or ()),
        "pytest_ok": pytest_ok, "pytest_status": pytest_status, "pytest_tail": pytest_out, "errors": errors,
    }


def _resolve_default_worker_model(sandbox: str) -> str:
    if sandbox != "read-only":
        return _profile.role_model("engineering-worker")
    prof = _profile.load_profile()
    if prof.get("quota_routing") is True and isinstance(prof.get("quota_pools"), dict) and prof["quota_pools"]:
        if (chosen := _profile.role_model("research-worker")) and not _profile.is_unmapped_role(chosen):
            return chosen
    models_map = prof.get("models") if isinstance(prof.get("models"), dict) else {}
    for role in ("research-worker", "frontier-worker", "independent-reviewer", "engineering-worker"):
        if models_map.get(role) and (chosen := _profile.role_model(role)) and not _profile.is_unmapped_role(chosen):
            return chosen
    return _profile.role_model("engineering-worker")


def _append_ledger(ledger: Path | None, record: dict[str, Any]) -> None:
    if ledger is None:
        return
    ledger.parent.mkdir(parents=True, exist_ok=True)
    record.setdefault("context_truncations", [])
    with ledger.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _error_result(
    *, task_id: str, model: str, requested_model: str, sandbox: str, returncode: int, msg: str,
    timeout: float | int, idle_timeout: Any, context_truncations: list[dict[str, Any]] | None = None,
    preexisting_dirty: list[str] | None = None, changed: list[str] | None = None,
    actual_model: str | None = None, policy_override: dict[str, Any] | None = None, ledger: Path | None = None,
) -> dict[str, Any]:
    actual = actual_model or model
    meter = _metering.compute_usage_meter(actual, None, elapsed_sec=0.0)
    policy = policy_override or _metering.build_asymmetric_policy(actual, sandbox=sandbox)
    result = {
        "ok": False, "task_id": task_id, "model": actual, "model_tier": policy["tier"], "scaffolding_policy": policy,
        "requested_model": requested_model, "actual_model": actual, "sandbox": sandbox, "returncode": returncode,
        "reply": "", "out_path": "", "stderr": msg, "usage_meter": meter, "usage_meter_line": _metering.format_usage_meter_line(meter),
        "gate": {"ok": False, "changed": changed or [], "protected_files": [], "pytest_ok": None, "pytest_status": "skipped", "pytest_tail": "", "errors": [msg]},
        "verify_ok": None, "verify_status": "skipped", "verify_tail": "", "timeout": timeout,
        "idle_timeout": None if idle_timeout is _exec.UNSET_IDLE_TIMEOUT else idle_timeout,
        "timed_out_reason": "", "preexisting_dirty": preexisting_dirty or [],
        "context_truncations": list(context_truncations or []), "timestamp": _dt.datetime.now().isoformat(timespec="seconds"),
    }
    _append_ledger(ledger, {k: v for k, v in result.items() if k != "reply"})
    return result


def _resolve_context_candidate(repo_res: Path, raw: str) -> tuple[Path | None, int | None, int | None, str | None, bool]:
    try:
        cand = Path(raw) if Path(raw).is_absolute() else (repo_res / raw)
        if cand.is_file():
            return cand.resolve(), None, None, None, False
        if m := _RANGE_RE.match(raw):
            base, start, end = m.group(1), int(m.group(2)), int(m.group(3))
            if start < 1 or end < start:
                return None, start, end, f"invalid line range: {raw}", False
            cand = Path(base) if Path(base).is_absolute() else (repo_res / base)
            return (cand.resolve(), start, end, None, False) if cand.is_file() else (None, start, end, None, True)
        head, sep, suffix = raw.rpartition(":")
        if sep and head and suffix and "/" not in suffix and "\\" not in suffix and "-" in suffix:
            cand = Path(head) if Path(head).is_absolute() else (repo_res / head)
            if cand.is_file():
                return None, None, None, f"malformed line range: {raw}", False
        return None, None, None, None, True
    except (OSError, RuntimeError, ValueError) as exc:
        return None, None, None, f"cannot resolve context path {raw}: {exc}", False


def resolve_context_tokens(repo: Path, raw_tokens: list[str]) -> list[str]:
    if not raw_tokens:
        return []
    try:
        repo_res = Path(repo).resolve()
    except (OSError, RuntimeError, ValueError):
        repo_res = Path(repo)
    resolved: list[str] = []
    for raw_tok in raw_tokens:
        if not (raw := str(raw_tok).strip()):
            continue
        _, _, _, err, is_missing = _resolve_context_candidate(repo_res, raw)
        if err or not is_missing or "," not in raw:
            resolved.append(raw)
        else:
            resolved.extend(part.strip() for part in raw.split(",") if part.strip())
    return resolved


def _pack_context_files(
    repo: Path, context_files: list[Path | str] | None, *, per_file_cap: int = DEFAULT_CONTEXT_FILE_CAP,
    total_cap: int = DEFAULT_CONTEXT_TOTAL_CAP, truncations_out: list[dict[str, Any]] | None = None,
    invalid_out: list[str] | None = None,
) -> tuple[str, list[str]]:
    truncs = truncations_out if truncations_out is not None else []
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
    blocks, missing, used = [], [], 0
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
            label = cand_res.relative_to(repo_res).as_posix() if cand_res.is_relative_to(repo_res) else f"[external:{cand_res.name}]"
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
            if not lines or start < 1 or end < start or end > len(lines):
                invalid.append(f"line range out of bounds: {label} (file has {len(lines)} lines)")
                continue
            txt = "".join(lines[start - 1 : end])
        orig_chars, content, reason = len(txt), txt, None
        if per_file_cap > 0 and len(content) > per_file_cap:
            content, reason = content[:per_file_cap], "per_file_cap"
        if total_cap > 0 and len(content) > (rem := max(0, total_cap - used)):
            if rem == 0:
                content, reason = "", "omitted_total_cap"
                blocks.append(f"=== FILE OMITTED (total context cap {total_cap} chars reached): {label} ===")
            else:
                content, reason = content[:rem], "total_cap"
        if reason is not None:
            truncs.append({"path": str(label), "kept_chars": len(content), "orig_chars": orig_chars, "reason": reason})
        used += len(content)
        if reason != "omitted_total_cap":
            suffix = f"\n... [TRUNCATED at {per_file_cap} chars]" if reason == "per_file_cap" else ("\n... [TRUNCATED by total context cap]" if reason == "total_cap" else "")
            blocks.append(f"=== FILE: {label} ===\n{(content + suffix).rstrip()}\n=== END FILE: {label} ===")
    return "\n\n".join(blocks), missing


def _auto_protect_paths(repo: Path, protect: list[str] | None, allow: list[str] | None) -> list[str]:
    eff_protect = list(protect or [])
    allow_norm = [a.replace("\\", "/").strip("/") for a in (allow or []) if str(a).strip()]
    skip_dirs = {".git", "__pycache__", ".pytest_cache", ".hypothesis", ".venv", "venv", "node_modules", ".gate_cache"}
    for p in sorted(repo.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(repo).as_posix()
        parts = rel.split("/")
        if any(pt in skip_dirs for pt in parts):
            continue
        fname = parts[-1].lower()
        is_test = any(pt in ("tests", "test", "eval") for pt in parts[:-1]) or fname.startswith("test_") or fname.endswith("_test.py") or fname == "conftest.py"
        if not is_test:
            continue
        allowed = any(rel == a or (rel.startswith(a + "/") and any(seg in ("tests", "test", "eval") for seg in a.split("/"))) for a in allow_norm)
        if not allowed and rel not in eff_protect:
            eff_protect.append(rel)
    return eff_protect


def _build_dispatch_prompt(
    *, prompt: str, repo: Path, sandbox: str, pure_reasoning: bool, isolate_no_browse: bool,
    policy: dict[str, Any], packed_ctx: str, allow: list[str] | None, eff_protect: list[str], verify_cmd: str,
) -> str:
    if policy["tier"] == "frontier":
        taste = ""
        if isolate_no_browse:
            browse_rule = "Boundary (pure-reasoning): all inputs are inlined below. Do NOT invoke shell/file-browsing commands.\n\n"
        elif sandbox == "read-only":
            browse_rule = "Boundary (read-only): do not create or modify any repository file.\n\n"
        else:
            browse_rule = "Boundary (workspace-write): modify only allowed scope; protected files and verifier gates run on exit.\n\n"
    else:
        taste = "" if (pure_reasoning or _TASTE_PROVIDER is None) else (_TASTE_PROVIDER(query=prompt[:200], project_root=repo, compact=True, anchor_limit=2) or "")
        if isolate_no_browse:
            browse_rule = (
                "Execution discipline (pure-reasoning / inlined context): ALL required equations, data, "
                "and source excerpts are inlined below. Do NOT invoke shell/file-browsing commands.\n\n"
            )
        elif sandbox == "read-only":
            browse_rule = (
                "Execution discipline (read-only analysis): NEVER create or modify any repository file. "
                "On Windows, bash/sh is POSIX (Git Bash): ALWAYS use `2>/dev/null` (NEVER `2>nul` or `>nul`). "
                "For large JSON/CSV/log files, run read-only inline Python (`PYTHONDONTWRITEBYTECODE=1` with `-B`). "
                f'Recall prior sessions lock-free via `obelisk --search "<query>" --no-refresh --limit 5 --project-path "{repo}"` '
                f'or `rds recall "<query>" --project "{repo}" --no-refresh --ai`.\n\n'
            )
        else:
            browse_rule = "Execution discipline (workspace-write): On Windows, bash/sh is POSIX (Git Bash) — ALWAYS use `2>/dev/null` (NEVER `2>nul` or `>nul`).\n\n"
    full = (f"{taste}\n\n" if taste else "") + browse_rule + prompt
    if not pure_reasoning and (hint_fn := _get_kernel_hook("build_worker_ctx_hint")) is not None:
        with contextlib.suppress(Exception):
            if hint := hint_fn(repo, prompt[:120]):
                full += f"\n\n{hint}"
    if packed_ctx:
        full += f"\n\n--- INLINED CONTEXT ---\n{packed_ctx}\n--- END CONTEXT ---"
    if allow:
        full += f"\n\nWrite scope (ONLY touch): {', '.join(allow)}"
    if eff_protect:
        full += f"\nProtected (DO NOT MODIFY): {', '.join(eff_protect)}"
    if verify_cmd and policy["tier"] == "frontier":
        full += f"\nKernel verifier (must pass): {verify_cmd}"
    return full


def _git_head_sha(repo: Path) -> str:
    win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False, **win_kw,
        )
        return (proc.stdout or "").strip()[:40] if proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _compute_diff_digest(repo: Path, changed: list[str]) -> str:
    h = hashlib.sha256()
    for rel in sorted(set(changed)):
        p = repo / rel
        h.update(rel.encode("utf-8", errors="replace") + b"\0")
        if p.is_file():
            with contextlib.suppress(OSError):
                h.update(hashlib.sha256(p.read_bytes()).hexdigest().encode("ascii"))
        else:
            h.update(b"__deleted__")
        h.update(b"\n")
    return h.hexdigest()


def _get_kernel_hook(name: str):
    hook = _state.DEFAULT_REGISTRAR.get_hook(name)
    if hook is None:
        with contextlib.suppress(Exception):
            from rds.kernel.cli import ensure_hooks_registered  # noqa: PLC0415
            ensure_hooks_registered()
        hook = _state.DEFAULT_REGISTRAR.get_hook(name)
    return hook if callable(hook) else None


def _emit_code_diff_ingest(repo: Path, code_diff: dict[str, Any]) -> str:
    """Append a code_diff node via kernel hook when `.rds/{context_graph,graph}/nodes.jsonl` exists."""
    has_g = any((repo / ".rds" / sub / "nodes.jsonl").is_file() for sub in ("context_graph", "graph"))
    if not has_g or (hook := _get_kernel_hook("ingest_code_diff")) is None:
        return ""
    try:
        nd = hook(**code_diff)
        return str(getattr(nd, "id", "") or ("ingested" if nd else ""))
    except Exception:
        return ""


def _run_win_long_verifier(verify_cmd: str, repo: Path, *, timeout_sec: int = 180) -> tuple[bool, str, str]:
    """Run oversized Windows verify_cmd via .ps1 (no cmd.exe 8,191-char cap, literal %, exact exit code)."""
    ps_exe = shutil.which("pwsh") or shutil.which("powershell.exe") or "powershell.exe"
    eff_cmd = verify_cmd.lstrip()
    if eff_cmd.startswith(('"', "'")):
        eff_cmd = "& " + eff_cmd
    body = (
        "$ErrorActionPreference = 'Stop'\r\n"
        "$global:LASTEXITCODE = 0\r\n"
        + eff_cmd
        + "\r\nif ($null -ne $LASTEXITCODE -and $LASTEXITCODE -ne 0) { exit [int]$LASTEXITCODE }\r\n"
    )
    with _exec.isolated_temp_dir(prefix="rds_ver_") as td:
        ps1 = Path(td) / "verify.ps1"
        ps1.write_text(body, encoding="utf-8-sig")
        argv = [ps_exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(ps1)]
        try:
            proc = _exec.run_subprocess_with_watchdog(
                argv, use_stdin=False, timeout=timeout_sec, idle_timeout=None,
                cwd=str(repo), encoding="utf-8", errors="replace",
                creationflags=_fs.WIN_NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200),
            )
            ok = proc.returncode == 0
            return ok, ("passed" if ok else "failed"), ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-800:]
        except subprocess.TimeoutExpired as exc:
            return False, "timeout", f"TimeoutExpired: verify_cmd exceeded {timeout_sec}s ({exc})"[-800:]
        except OSError as exc:
            return False, "failed", f"{type(exc).__name__}: {exc}"[-800:]


def _run_verify_step(verify_cmd: str, repo: Path) -> tuple[bool, str, str]:
    if subprocess.run is _REAL_SUBPROCESS_RUN:
        if os.name == "nt" and len(verify_cmd) > _WIN_CMDLINE_SAFE_CHARS:
            return _run_win_long_verifier(verify_cmd, repo, timeout_sec=180)
        ver = _exec.run_local_verifier(verify_cmd, repo, timeout_sec=180)
        ok = ver["status"] == "passed"
        status = "timeout" if ver.get("error") == "VERIFIER_TIMEOUT" else ("passed" if ok else "failed")
        return ok, status, ((ver.get("stdout_tail") or "") + "\n" + (ver.get("stderr_tail") or "")).strip()[-800:]
    try:
        vproc = subprocess.run(verify_cmd, cwd=repo, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, check=False)
        ok = vproc.returncode == 0
        return ok, ("passed" if ok else "failed"), ((vproc.stdout or "") + "\n" + (vproc.stderr or "")).strip()[-800:]
    except subprocess.TimeoutExpired as exc:
        return False, "timeout", f"TimeoutExpired: verify_cmd exceeded 180s ({exc})"[-800:]
    except OSError as exc:
        return False, "failed", f"{type(exc).__name__}: {exc}"[-800:]


def dispatch_worker(
    *, repo: Path, task_id: str, prompt: str, model: str = "", tier: str = "", harness: str = "",
    author_model: str = "", auto_escalate: bool = False, escalate_after: int = 2, max_tier: str = "flagship",
    effort: str = "high", fast: bool | None = None, sandbox: str = "workspace-write",
    allow: list[str] | None = None, protect: list[str] | None = None, context_files: list[Path | str] | None = None,
    pure_reasoning: bool = False, per_file_cap: int = DEFAULT_CONTEXT_FILE_CAP, total_cap: int = DEFAULT_CONTEXT_TOTAL_CAP,
    strict_context: bool = False, enforce_tier_guardrails: bool = False, pytest_targets: list[str] | None = None,
    verify_cmd: str = "", timeout: float | int = _exec.DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = _exec.UNSET_IDLE_TIMEOUT,
    allow_dirty: bool = False, out_path: Path | None = None, ledger: Path | None = None, runner=None,
    verifier_fn: Callable[[str, Path], tuple[bool, str, str]] | None = None,
) -> dict[str, Any]:
    """Dispatch one isolated worker with optional capability-tier routing, SHA gates, and verify auto-escalation."""
    eff_tier, eff_harness, fallback_pairs = (tier or "").strip().lower(), (harness or "").strip().lower(), []
    if eff_tier:
        sel = _route.select_harness(eff_harness or "auto", tier=eff_tier, write_enabled=(sandbox != "read-only"), model=model, author_model=author_model)
        if sel.get("ok") is False:
            return _error_result(
                task_id=task_id, model=model, requested_model=model, sandbox=sandbox, returncode=2,
                msg=str(sel.get("error") or sel.get("error_code") or "tier routing failed"),
                timeout=timeout, idle_timeout=idle_timeout, ledger=ledger,
            )
        eff_harness, eff_model, fallback_pairs = str(sel.get("harness") or eff_harness), str(sel.get("model") or model), list(sel.get("fallback_pairs") or [])
    else:
        eff_model = _profile.role_model(model) if model else _resolve_default_worker_model(sandbox)
    if _exec.is_disallowed_pi_gemini(eff_model) and eff_harness in ("", "pi"):
        return _error_result(
            task_id=task_id, model=eff_model, requested_model=eff_model, sandbox=sandbox, returncode=2,
            msg=f"OFFICIAL_PATH_ONLY: `{eff_model}` cannot route Gemini through `pi`; use official `agy` or `gemini`",
            timeout=timeout, idle_timeout=idle_timeout, ledger=ledger,
        )

    truncations, invalid_ctx = [], []
    err_kw = dict(task_id=task_id, model=eff_model, requested_model=eff_model, sandbox=sandbox, returncode=2, timeout=timeout, idle_timeout=idle_timeout, ledger=ledger)
    if per_file_cap < 0 or total_cap < 0:
        cap_msg = f"context caps must be non-negative (0 disables a cap): per_file_cap={per_file_cap}, total_cap={total_cap}"
        return _error_result(**err_kw, msg=cap_msg, context_truncations=truncations)
    if pure_reasoning and (sandbox != "read-only" or allow or verify_cmd):
        return _error_result(**err_kw, msg="invalid mode combination: --pure requires read-only mode without --write/--allow/--verify-cmd", context_truncations=truncations)
    try:
        repo = repo.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        return _error_result(**err_kw, msg=f"cannot resolve repo {repo}: {exc}")

    packed_ctx, missing_ctx = _pack_context_files(repo, context_files, per_file_cap=per_file_cap, total_cap=total_cap, truncations_out=truncations, invalid_out=invalid_ctx)
    if invalid_ctx:
        return _error_result(**err_kw, msg=f"invalid --context input: {'; '.join(invalid_ctx)}", context_truncations=truncations)
    if missing_ctx:
        return _error_result(**err_kw, msg=f"explicit --context file(s) not found: {', '.join(missing_ctx)}", context_truncations=truncations)
    if strict_context and truncations:
        details = ", ".join(f"{t['path']} ({t['kept_chars']}/{t['orig_chars']}, {t['reason']})" for t in truncations)
        return _error_result(**err_kw, msg=f"strict context refused truncated file(s): {details}", context_truncations=truncations)

    if sandbox != "read-only":
        win_kw_g = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
        try:
            chk_git = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, **win_kw_g,
            )
        except OSError as exc:
            return _error_result(**err_kw, msg=f"workspace-write refused (git unavailable): {exc}")
        if chk_git.returncode != 0 or chk_git.stdout.strip().lower() != "true":
            return _error_result(**err_kw, msg=f"workspace-write refused on non-git directory (cannot audit modifications): {repo}")

    preexisting_dirty = [] if pure_reasoning else git_changed_files(repo)
    baseline_dirty = snapshot_dirty_hashes(repo) if ((allow_dirty or sandbox == "read-only") and preexisting_dirty and not pure_reasoning) else None
    if sandbox != "read-only" and not allow_dirty and preexisting_dirty:
        dirty_msg = (
            f"workspace-write refused on dirty tree (parallel session edits: {preexisting_dirty[:5]}). "
            "Use read-only mode, isolate a worktree, or pass --allow-dirty."
        )
        return _error_result(**err_kw, msg=dirty_msg, preexisting_dirty=preexisting_dirty[:20], changed=preexisting_dirty)

    eff_protect = [] if (sandbox == "read-only" or pure_reasoning) else _auto_protect_paths(repo, protect, allow)
    protected_before = {} if pure_reasoning else hash_paths(repo, eff_protect)
    pol_kw = dict(
        sandbox=sandbox, write_enabled=(sandbox != "read-only"), verify_cmd=verify_cmd,
        pytest_targets=pytest_targets, protect=eff_protect, allow=allow,
        context_files=context_files, strict_context=strict_context,
    )
    policy = _metering.build_asymmetric_policy(eff_model, **pol_kw)
    if enforce_tier_guardrails and policy["advisories"]:
        return _error_result(**err_kw, msg="worker-tier guardrails required: " + "; ".join(policy["advisories"]), context_truncations=truncations, policy_override=policy)

    isolate_no_browse = (sandbox == "read-only") and (bool(pure_reasoning) or bool(context_files))
    eff_runner = runner if runner is not None else (None if subprocess.run is _REAL_SUBPROCESS_RUN else subprocess.run)
    backend = _exec.detect_provider_backend()
    safe_tid = re.sub(r"[^A-Za-z0-9._-]+", "_", str(task_id or "task")).strip("._-")[:48] or "task"

    cur_tier, cur_harness, cur_model, cur_fb_pairs = (eff_tier or "bulk-free"), eff_harness, eff_model, list(fallback_pairs)
    escalation_history, consec_verify_fails, feedback_suffix = [], 0, ""
    max_rounds = (max(1, int(escalate_after)) + 2) if (auto_escalate and verify_cmd and sandbox != "read-only") else 1
    rc, harness_ok, reply, stderr, timed_out_reason, actual_model, actual_backend = 1, False, "", "", "", cur_model, backend
    reported_usage, exec_elapsed, full_prompt = None, 0.0, ""
    activity_state: dict[str, Any] = {"count": 0, "last_ts": 0.0}

    def _on_activity(_line: str) -> None:
        activity_state["count"] += 1
        activity_state["last_ts"] = time.monotonic()

    gate: dict[str, Any] = {"ok": True, "changed": [], "all_changed": [], "protected_files": [], "pytest_ok": None, "pytest_status": "skipped", "pytest_tail": "", "errors": []}
    verify_ok, verify_status, verify_out, verify_wall_ms, last_discipline = None, "skipped", "", 0.0, {}

    for round_idx in range(max_rounds):
        cur_policy = _metering.build_asymmetric_policy(cur_model, **pol_kw)
        full_prompt = _build_dispatch_prompt(
            prompt=prompt + feedback_suffix, repo=repo, sandbox=sandbox, pure_reasoning=pure_reasoning,
            isolate_no_browse=isolate_no_browse, policy=cur_policy, packed_ctx=packed_ctx,
            allow=allow, eff_protect=eff_protect, verify_cmd=verify_cmd,
        )
        t_exec_0 = time.perf_counter()
        with _exec.isolated_temp_dir(prefix=f"rds_disp_{safe_tid}_") as td:
            out_file, run_cwd = Path(td) / "reply.txt", repo
            (Path(td) / "prompt.md").write_text(full_prompt, encoding="utf-8")
            if isolate_no_browse:
                run_cwd = Path(td) / "pure_ctx"
                run_cwd.mkdir(parents=True, exist_ok=True)
                (run_cwd / "AGENTS.md").write_text("# Pure Reasoning Sandbox\nAll inputs are inlined in the prompt. Reason directly without shell commands.\n", encoding="utf-8")
            if cur_harness and cur_harness != "auto":
                eff_h_to = 0 if timeout is None else timeout
                sp_res = _harness.spawn(
                    cur_harness, full_prompt, cwd=run_cwd, model=cur_model, write_enabled=(sandbox != "read-only"),
                    pure_reasoning=isolate_no_browse, timeout=eff_h_to, idle_timeout=idle_timeout, role=safe_tid,
                    fast=fast, effort=effort, on_activity=_on_activity, runner=eff_runner, fallback_pairs=cur_fb_pairs,
                )
                harness_ok = bool(sp_res.get("ok"))
                raw_rc = sp_res.get("returncode")
                rc = 0 if harness_ok else (int(raw_rc) if raw_rc not in (None, 0) else 1)
                reply, stderr = str(sp_res.get("text") or ""), str(sp_res.get("stderr") or sp_res.get("error") or "")[-600:]
                actual_model, actual_backend, reported_usage = str(sp_res.get("model") or cur_model), str(sp_res.get("harness") or cur_harness), sp_res.get("token_usage")
                timed_out_reason = "idle_timeout" if "IdleTimeoutExpired" in stderr else ("wall_timeout" if "TimeoutExpired" in stderr else "")
            else:
                prefer_pi = str(_profile.load_profile().get("harness_preference") or "").strip().lower() == "pi-first"
                try:
                    cmd = _exec.build_codex_exec_cmd(
                        cwd=run_cwd, model=cur_model, effort=effort, sandbox=sandbox, out_file=out_file,
                        ephemeral=True, backend=backend, pure_reasoning=isolate_no_browse, fast=fast, prefer_pi=prefer_pi,
                    )
                    if os.name == "nt" and len(subprocess.list2cmdline(cmd)) > 24000:
                        raise OSError("WINDOWS_CMDLINE_LIMIT: argv exceeds safe CreateProcess length; prompt must flow via stdin")
                    actual_backend = "pi" if _exec.is_pi_cmd(cmd) else backend
                    win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
                    proc = _exec.run_agent_exec(
                        cmd, prompt=full_prompt, cwd=run_cwd, model=cur_model, effort=effort, sandbox=sandbox,
                        out_file=out_file, timeout=timeout, idle_timeout=idle_timeout, runner=eff_runner, backend=backend,
                        on_activity=_on_activity, capture_output=True, text=True, encoding="utf-8", errors="replace",
                        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), **win_kw,
                    )
                    rc = proc.returncode
                    harness_ok = (rc == 0)
                    actual_model = str(getattr(proc, "actual_model", "") or cur_model)
                    actual_backend = str(getattr(proc, "backend", "") or actual_backend)
                    reported_usage = getattr(proc, "token_usage", None)
                    reply = out_file.read_text(encoding="utf-8-sig", errors="replace") if out_file.is_file() else (proc.stdout or "")
                    raw_err = (proc.stderr or "").strip()
                    err_lines = [ln for ln in raw_err.splitlines() if "WARN " not in ln]
                    stderr = ("\n".join(err_lines) if err_lines else raw_err)[-600:]
                except _exec.IdleTimeoutExpired as exc:
                    rc, harness_ok, reply, stderr, timed_out_reason = 1, False, "", f"{type(exc).__name__}: {exc}", "idle_timeout"
                except subprocess.TimeoutExpired as exc:
                    hint = " | HINT: retry with --pure / --context <file> or --timeout 0" if (sandbox == "read-only" and not isolate_no_browse) else ""
                    rc, harness_ok, reply, stderr, timed_out_reason = 1, False, "", f"{type(exc).__name__}: {exc}{hint}", "wall_timeout"
                except (PermissionError, OSError) as exc:
                    rc, harness_ok, reply, stderr = (2 if isinstance(exc, PermissionError) else 1), False, "", f"{type(exc).__name__}: {exc}"
        exec_elapsed += time.perf_counter() - t_exec_0

        gate_kw = dict(
            allow=(allow if sandbox != "read-only" else None), protected_before=(protected_before or None),
            baseline_dirty_hashes=baseline_dirty, read_only=(sandbox == "read-only"),
        )
        gate = (
            {"ok": True, "changed": [], "all_changed": [], "protected_files": [], "pytest_ok": None, "pytest_status": "skipped", "pytest_tail": "", "errors": []}
            if pure_reasoning
            else verify_workspace_gate(repo, pytest_targets=(pytest_targets or None), **gate_kw)
        )
        verify_ok, verify_status, verify_out = None, "skipped", ""
        if verify_cmd and harness_ok and rc == 0 and gate["ok"]:
            t_v0 = time.perf_counter()
            verify_ok, verify_status, verify_out = (verifier_fn(verify_cmd, repo) if verifier_fn is not None else _run_verify_step(verify_cmd, repo))
            verify_wall_ms = round((time.perf_counter() - t_v0) * 1000.0, 2)
            if verify_ok:
                post_gate = verify_workspace_gate(repo, **gate_kw)
                if not post_gate["ok"]:
                    gate = post_gate
            if sandbox != "read-only" and not pure_reasoning and (d_fn := _get_kernel_hook("on_verify_outcome")) is not None:
                last_discipline = d_fn(repo, task_id=task_id, verify_cmd=verify_cmd, verify_ok=bool(verify_ok and gate["ok"]), verify_tail=verify_out) or {}

        locked_out = bool((last_discipline.get("strike") or {}).get("locked_out"))
        if (harness_ok and rc == 0 and gate["ok"] and verify_ok is not False) or not auto_escalate or round_idx + 1 >= max_rounds or verify_ok is not False or locked_out:
            break
        consec_verify_fails += 1
        disc_note = ""
        if last_discipline.get("crutches", {}).get("crutch_count"):
            disc_note += f"\nCrutches detected: {last_discipline['crutches']['crutch_count']} ({last_discipline['crutches']['verdict']})."
        if adv := last_discipline.get("adversary_packet"):
            disc_note += f"\nLOCAL_PATCH_LOCKED_OUT (strike>=2) — zero-history adversary audit:\n{str(adv.get('prompt') or '')[:1200]}"
        feedback_suffix = f"\n\nPrevious attempt failed verifier `{verify_cmd}`:\n```\n{verify_out}\n```{disc_note}\nFix the failure cleanly."
        if nxt_tier := _route.next_escalation_tier(cur_tier, consecutive_failures=consec_verify_fails, escalate_after=escalate_after, max_tier=max_tier):
            sel_up = _route.select_harness("auto", tier=nxt_tier, write_enabled=(sandbox != "read-only"))
            escalation_history.append({"from_tier": cur_tier, "to_tier": nxt_tier, "model": sel_up.get("model"), "harness": sel_up.get("harness")})
            cur_tier, cur_harness, cur_model = nxt_tier, str(sel_up.get("harness") or cur_harness), str(sel_up.get("model") or cur_model)
            cur_fb_pairs, consec_verify_fails = list(sel_up.get("fallback_pairs") or []), 0

    raw_idle = _exec.effective_idle_timeout(eff_model, idle_timeout, timeout, explicit=(idle_timeout is not _exec.UNSET_IDLE_TIMEOUT), effort=effort)
    idle_report = int(raw_idle) if isinstance(raw_idle, float) and raw_idle.is_integer() else raw_idle
    ok, full_reply = bool(harness_ok and (rc == 0) and gate["ok"] and (verify_ok is not False)), reply.strip()
    if out_path is not None and full_reply:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(full_reply + "\n", encoding="utf-8")
    actual_policy = _metering.build_asymmetric_policy(actual_model, **pol_kw)
    if enforce_tier_guardrails and actual_policy["advisories"]:
        gate, ok = dict(gate, ok=False, errors=[*(gate.get("errors") or []), *actual_policy["advisories"]]), False
    meter = _metering.compute_usage_meter(actual_model, reported_usage, elapsed_sec=exec_elapsed, estimated_prompt_chars=len(full_prompt), estimated_reply_chars=len(full_reply))
    result = {
        "ok": ok, "task_id": task_id, "model": actual_model, "model_tier": actual_policy["tier"],
        "capability_tier": cur_tier if eff_tier else "", "harness": actual_backend, "scaffolding_policy": actual_policy,
        "requested_model": eff_model, "actual_model": actual_model, "sandbox": sandbox, "returncode": rc,
        "reply": full_reply[: (24000 if sandbox == "read-only" else 4000)], "out_path": str(out_path) if out_path else "",
        "stderr": stderr, "usage_meter": meter, "usage_meter_line": _metering.format_usage_meter_line(meter), "gate": gate,
        "verify_ok": verify_ok, "verify_status": verify_status, "verify_tail": verify_out, "escalations": escalation_history,
        "timeout": timeout, "idle_timeout": idle_report, "timed_out_reason": timed_out_reason,
        "activity_events": activity_state["count"],
        "preexisting_dirty": preexisting_dirty[:20], "context_truncations": truncations,
        "timestamp": _dt.datetime.now().isoformat(timespec="seconds"),
    }
    diff_id = ""
    if ok and sandbox != "read-only" and not pure_reasoning:
        ch_files = list(gate.get("changed") or [])
        code_files = [f for f in ch_files if not str(f).replace("\\", "/").startswith(".rds/")]
        code_diff_meta = {
            "repo_root": str(repo), "task_id": task_id, "changed_files": ch_files, "commit_sha": _git_head_sha(repo),
            "diff_sha256": _compute_diff_digest(repo, ch_files), "model": actual_model, "harness": actual_backend,
            "verify_status": verify_status, "verify_ok": verify_ok,
        }
        diff_id = _emit_code_diff_ingest(repo, code_diff_meta) if code_files else ""
        result.update(code_diff=code_diff_meta, code_diff_ingested=bool(diff_id), code_diff_id=diff_id)
    if verify_ok is not None and sandbox != "read-only" and not pure_reasoning and (act_fn := _get_kernel_hook("record_exec_act")) is not None:
        result["exec_act"] = act_fn(
            repo, op="dispatch.verify", cmd=verify_cmd, code_sha=_git_head_sha(repo), inputs=list(gate.get("changed") or []),
            outputs=([str(out_path)] if out_path else ()), exit_code=(0 if verify_ok else 1), wall_ms=verify_wall_ms,
            parent_ids=([diff_id] if diff_id and diff_id != "ingested" else ()), model=actual_model, harness=actual_backend,
        )
    if last_discipline:
        result["discipline"] = last_discipline
    if full_reply and (cap_fn := _get_kernel_hook("capture_ctx_fences")) is not None:
        try:
            cap = cap_fn(repo, full_reply, apply=(ok and sandbox != "read-only" and not pure_reasoning))
            for src_k, dst_k in (("proposals", "ctx_proposals"), ("captured", "ctx_auto_captured"), ("errors", "ctx_capture_errors")):
                if cap.get(src_k):
                    result[dst_k] = cap[src_k]
        except Exception as exc:
            result.setdefault("ctx_capture_errors", []).append(f"{type(exc).__name__}:{exc}")
    _append_ledger(ledger, {k: v for k, v in result.items() if k != "reply"})
    offload_fn = _OFFLOAD_RECORDER or _state.DEFAULT_REGISTRAR.get_hook("offload_recorder")
    offload_kind = "dispatch_read_only" if sandbox == "read-only" else "dispatch_write"
    if offload_fn is not None:
        with contextlib.suppress(Exception):
            offload_fn(offload_kind, actual_model, transport=actual_backend, meta={"ok": ok, "requested_model": eff_model})
    else:
        with contextlib.suppress(OSError):
            _fs.append_jsonl(_quota._cache_file("offload_stats.jsonl"), {
                "ts": _dt.datetime.now().isoformat(timespec="seconds"), "kind": offload_kind,
                "model": actual_model, "transport": actual_backend, "ok": ok, "requested_model": eff_model,
            })
    return result


def cmd_ask(rest: list[str], *, main_fn=None, workspace_fn=None) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print(
            'Usage: rds ask [--tier bulk-free|workhorse|flagship|redteam] [--harness H] [--auto-escalate] '
            '[--fast|--no-fast] [--model M] [--effort E] [--pure] [--context f1,f2] [--strict-context] '
            '[--write p1,p2] [--protect p1,p2] [--verify "cmd"] [--repo DIR] [--timeout SEC] '
            '[--allow-dirty] [--adversary] [--json] "<prompt>"'
        )
        return 0
    opts, writes, protects, contexts, prompt_parts, bflags = {}, [], [], [], [], set()
    val_flags = {
        "-m": "model", "--model": "model", "--tier": "tier", "--harness": "harness", "--author-model": "author_model",
        "--effort": "effort", "--out": "out", "--verify": "verify", "--repo": "repo", "--timeout": "timeout",
        "--idle-timeout": "idle_timeout", "--max-context-file-chars": "max_context_file_chars",
        "--max-context-chars": "max_context_chars", "--prompt-file": "prompt_file",
    }
    bool_flags = {"--allow-dirty", "--pure", "--no-browse", "--json", "--strict-context", "--enforce-tier-guardrails", "--fast", "--no-fast", "--auto-escalate"}
    retired_flags = {"--thread", "--async", "--purpose", "--handoff", "--max-turns"}
    list_flags = {"--write", "--protect", "--context"}
    all_flags = set(val_flags) | bool_flags | retired_flags | list_flags | {"--"}

    def _store(k: str, v: str) -> None:
        if k in val_flags:
            opts[val_flags[k]] = v
        elif k in ("--write", "--protect"):
            (writes if k == "--write" else protects).extend(p.strip() for p in v.split(",") if p.strip())
        else:
            contexts.append(v)

    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--":
            prompt_parts.extend(rest[i + 1 :])
            break
        if tok in val_flags or tok in list_flags:
            if i + 1 >= len(rest) or rest[i + 1] in all_flags or rest[i + 1].startswith("--"):
                print(f"rds ask: {tok} requires a value", file=sys.stderr)
                return 2
            _store(tok, rest[i + 1])
            i += 2
        elif tok.startswith("--") and "=" in tok and tok.split("=", 1)[0] in (set(val_flags) | list_flags):
            k, v = tok.split("=", 1)
            if not v:
                print(f"rds ask: {k} requires a value", file=sys.stderr)
                return 2
            _store(k, v)
            i += 1
        elif tok in bool_flags:
            bflags.add(tok)
            i += 1
        elif (fk := tok.split("=", 1)[0] if tok.startswith("--") else tok) in retired_flags:
            print(f"rds ask: {fk} was retired; use `rds swarm` for multi-turn or one-shot `rds ask`.", file=sys.stderr)
            return 2
        elif tok.startswith("-") and len(tok) > 1:
            print(f"rds ask: unknown option {tok!r} (pass `--` before prompt text starting with `-`)", file=sys.stderr)
            return 2
        else:
            prompt_parts.append(tok)
            i += 1

    if "--fast" in bflags and "--no-fast" in bflags:
        print("rds ask: --fast and --no-fast are mutually exclusive", file=sys.stderr)
        return 2
    pure_mode = bool(bflags & {"--pure", "--no-browse"})
    if pure_mode and writes:
        print("rds ask: --pure cannot be combined with --write", file=sys.stderr)
        return 2
    prompt_text = " ".join(prompt_parts).strip()
    if pf_opt := opts.get("prompt_file"):
        try:
            pf_txt = sys.stdin.read() if pf_opt == "-" else Path(pf_opt).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            print(f"rds ask: cannot read --prompt-file {pf_opt}: {exc}", file=sys.stderr)
            return 2
        prompt_text = f"{pf_txt.rstrip()}\n\n{prompt_text}".strip() if prompt_text else pf_txt.strip()
    elif prompt_text == "-":
        prompt_text = sys.stdin.read().strip()
    if not prompt_text:
        print("rds ask: missing prompt text", file=sys.stderr)
        return 2

    ws_lookup = workspace_fn if callable(workspace_fn) else _workspace.discover_workspace
    repo_root = Path(ws_lookup(Path(opts["repo"]) if "repo" in opts else None)["project_root"])
    if contexts:
        contexts = resolve_context_tokens(repo_root, contexts)
    with _exec.isolated_temp_dir(prefix="rds_ask_") as td:
        (Path(td) / "prompt.md").write_text(prompt_text + "\n", encoding="utf-8")
        argv = [
            "--repo", str(repo_root), "--task-id", f"ask-{Path(td).name[-6:]}",
            "--prompt-file", str(Path(td) / "prompt.md"), "--sandbox", "workspace-write" if writes else "read-only",
        ]
        for flag, vals in (("--allow", writes), ("--protect", protects), ("--context", contexts)):
            argv.extend(x for v in vals for x in (flag, v))
        fwd_bools = ("--strict-context", "--enforce-tier-guardrails", "--allow-dirty", "--json", "--fast", "--no-fast", "--auto-escalate")
        argv.extend(fl for on, fl in ((pure_mode, "--pure"), *[(f in bflags, f) for f in fwd_bools]) if on)
        fwd_opts = (
            ("model", "--model"), ("tier", "--tier"), ("harness", "--harness"), ("author_model", "--author-model"),
            ("effort", "--effort"), ("out", "--out"), ("verify", "--verify-cmd"), ("timeout", "--timeout"),
            ("idle_timeout", "--idle-timeout"), ("max_context_file_chars", "--max-context-file-chars"), ("max_context_chars", "--max-context-chars"),
        )
        argv.extend(x for k, fl in fwd_opts if opts.get(k) not in (None, "") for x in (fl, opts[k]))
        return int((main_fn if callable(main_fn) else main)(argv) or 0)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Dispatch one isolated worker and independently verify workspace edits.")
    for fl, kw in (
        ("--repo", {"type": Path, "default": Path(".")}), ("--task-id", {"default": "task"}),
        ("--prompt-file", {"type": Path, "default": None}), ("--prompt", {"default": ""}),
        ("--model", {"default": ""}), ("--tier", {"choices": ("", *_route.CAPABILITY_TIERS), "default": ""}),
        ("--harness", {"default": ""}), ("--author-model", {"default": ""}),
        ("--auto-escalate", {"action": "store_true"}), ("--effort", {"default": "high"}),
        ("--sandbox", {"choices": ("read-only", "workspace-write"), "default": "workspace-write"}),
        ("--allow", {"action": "append", "default": []}), ("--protect", {"action": "append", "default": []}),
        ("--context", {"action": "append", "type": str, "default": []}),
        ("--max-context-file-chars", {"type": int, "default": DEFAULT_CONTEXT_FILE_CAP}),
        ("--max-context-chars", {"type": int, "default": DEFAULT_CONTEXT_TOTAL_CAP}),
        ("--strict-context", {"action": "store_true"}), ("--enforce-tier-guardrails", {"action": "store_true"}),
        ("--pytest-target", {"action": "append", "default": []}), ("--verify-cmd", {"default": ""}),
        ("--timeout", {"type": int, "default": _exec.DEFAULT_EXEC_TIMEOUT}), ("--idle-timeout", {"type": int, "default": None}),
        ("--allow-dirty", {"action": "store_true"}), ("--out", {"type": Path, "default": None}),
        ("--ledger", {"type": Path, "default": None}), ("--json", {"action": "store_true"}),
    ):
        ap.add_argument(fl, **kw)
    ap.add_argument("--pure", "--no-browse", dest="pure", action="store_true")
    fast_grp = ap.add_mutually_exclusive_group()
    fast_grp.add_argument("--fast", dest="fast", action="store_true", default=None)
    fast_grp.add_argument("--no-fast", dest="fast", action="store_false", default=None)
    args = ap.parse_args(argv)

    if args.prompt_file:
        try:
            prompt = args.prompt_file.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            print(f"dispatch: cannot read --prompt-file {args.prompt_file}: {exc}", file=sys.stderr)
            return 2
    else:
        prompt = args.prompt
    if not prompt.strip():
        ap.error("provide --prompt or --prompt-file")
    res = dispatch_worker(
        repo=args.repo, task_id=args.task_id, prompt=prompt, model=args.model, tier=args.tier, harness=args.harness,
        author_model=args.author_model, auto_escalate=bool(args.auto_escalate), effort=args.effort, fast=args.fast,
        sandbox=args.sandbox, allow=args.allow or None, protect=args.protect or None, context_files=args.context or None,
        pure_reasoning=bool(args.pure), per_file_cap=args.max_context_file_chars, total_cap=args.max_context_chars,
        strict_context=bool(args.strict_context), enforce_tier_guardrails=bool(args.enforce_tier_guardrails),
        pytest_targets=args.pytest_target or None, verify_cmd=args.verify_cmd, timeout=args.timeout,
        idle_timeout=(_exec.UNSET_IDLE_TIMEOUT if args.idle_timeout is None else args.idle_timeout),
        allow_dirty=args.allow_dirty, out_path=args.out, ledger=args.ledger,
    )
    if res["returncode"] == 0 and res.get("context_truncations"):
        print(f"[WARN] context truncated: {', '.join(str(it.get('path', '')) for it in res['context_truncations'])}", file=sys.stderr)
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
