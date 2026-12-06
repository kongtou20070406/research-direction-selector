"""Dispatch one Codex worker and independently accept workspace edits."""

import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timezone
from io import StringIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from uuid import uuid4

if __package__:
    from . import rds_profile, sessions
else:
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR not in sys.path:
        sys.path.insert(0, _SCRIPT_DIR)
    import rds_profile
    import sessions

_WIN_KW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def _claim_worker_scope(repo: Path, task_id: str, allow: list[str]) -> None:
    """Best-effort register worker write scope in shared .agents/sessions.json when repo uses .agents/."""
    if not sessions.board_path(repo).parent.is_dir():
        return
    try:
        sessions.claim(repo, f"worker:{task_id}", task=f"dispatch_gpt:{task_id}", scope=allow, role="worker", force=True)
    except (OSError, ValueError, TimeoutError):
        return


def _release_worker_scope(repo: Path, task_id: str) -> None:
    if sessions.board_path(repo).parent.is_dir():
        try:
            sessions.release(repo, f"worker:{task_id}")
        except (OSError, ValueError, TimeoutError):
            return


GATE = Path(__file__).resolve().parents[1] / "skills/research-gate/scripts/accept_worker_deliverable.py"
SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"
FALLBACK_SKILLS_DIR = Path.home() / ".gemini" / "config" / "skills"
LAYOUT_AUDIT = SKILLS_DIR / "latex-typeset" / "scripts" / "layout_audit.py"
SANDBOX_NOTE = (
    "Inside the Windows Codex sandbox, do not run pytest, py_compile, or git clone (ACLs block temp dirs/pipes and disk caches fail hygiene).\n"
    "For self-verification before finishing, run zero-disk in-memory checks via `python -E -s -X utf8 -B -c \"import ast, pathlib; ...\"` (syntax parse + small in-memory function/tensor shape smoke checks; write zero files, caches, or __pycache__).\n"
    "Never mask errors with silent `except` fallbacks, `load_state_dict(..., strict=False)`, or hardcoded early loop `break`s—the host AST gate rejects them automatically.\n"
    "Stay strictly within allowed paths, never touch protected paths, claim PASS/DONE only when edits and in-memory checks succeed, or report `Verdict: BLOCKED` with the exact blocker.\n"
    "The host runs full acceptance, AST quality checks, and pytest outside the sandbox after you exit."
)


def build_sandbox_note(allow: list[str], protect: list[str]) -> str:
    scope = f"Scope: allow=[{', '.join(allow)}]" + (f" | protect=[{', '.join(protect)}]" if protect else "")
    return f"{SANDBOX_NOTE}\n{scope}"


def _format_fn_sig(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = node.args
    parts: list[str] = [a.arg for a in args.posonlyargs]
    if args.posonlyargs:
        parts.append("/")
    parts.extend(a.arg for a in args.args)
    if args.vararg:
        parts.append(f"*{args.vararg.arg}")
    elif args.kwonlyargs:
        parts.append("*")
    parts.extend(a.arg for a in args.kwonlyargs)
    if args.kwarg:
        parts.append(f"**{args.kwarg.arg}")
    ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None and hasattr(ast, "unparse") else ""
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    return f"{prefix}{node.name}({', '.join(parts)}){ret}"


def build_interface_contract(repo: Path, allow: list[str], *, pytest_target: str = "", verify_cmd: str = "", max_chars: int = 2400) -> str:
    """Extract 0-token AST signatures from allowed Python targets + test names to raise one-shot accuracy."""
    py_files: list[Path] = []
    seen: set[Path] = set()
    for rel in allow:
        cand = (repo / rel).resolve()
        if cand.is_file() and cand.suffix == ".py" and cand not in seen:
            seen.add(cand)
            py_files.append(cand)
        elif cand.is_dir():
            for p in sorted(cand.rglob("*.py")):
                if p not in seen and "__pycache__" not in p.parts:
                    seen.add(p)
                    py_files.append(p)
                    if len(py_files) >= 8:
                        break
        if len(py_files) >= 8:
            break

    has_new_target = any(not (repo / rel).exists() for rel in allow)
    sig_lines: list[str] = []
    for p in py_files:
        try:
            tree = ast.parse(p.read_text(encoding="utf-8-sig", errors="replace"))
        except (OSError, SyntaxError):
            continue
        file_sigs: list[str] = []
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                methods = [
                    _format_fn_sig(sub)
                    for sub in node.body
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and (not sub.name.startswith("__") or sub.name in ("__init__", "__call__"))
                ][:6]
                tail = f"  [{'; '.join(methods)}]" if methods else ""
                file_sigs.append(f"  class {node.name}{tail}")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                file_sigs.append(f"  {_format_fn_sig(node)}")
            if len(file_sigs) >= 12:
                break
        if file_sigs:
            try:
                rel_name = p.relative_to(repo).as_posix()
            except ValueError:
                rel_name = p.name
            sig_lines.append(f"- {rel_name}:")
            sig_lines.extend(file_sigs)

    test_names: list[str] = []
    if pytest_target and (sig_lines or (verify_cmd or "").strip() or has_new_target or not py_files):
        tpath = (repo / pytest_target).resolve()
        tfiles = [tpath] if tpath.is_file() and tpath.suffix == ".py" else (
            sorted(p for p in tpath.rglob("test_*.py") if "__pycache__" not in p.parts)[:4] if tpath.is_dir() else []
        )
        for tf in tfiles:
            try:
                ttree = ast.parse(tf.read_text(encoding="utf-8-sig", errors="replace"))
            except (OSError, SyntaxError):
                continue
            for node in ttree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                    test_names.append(node.name)
                elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                    for sub in node.body:
                        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name.startswith("test_"):
                            test_names.append(f"{node.name}.{sub.name}")
                            if len(test_names) >= 20:
                                break
                if len(test_names) >= 20:
                    break
            if len(test_names) >= 20:
                break

    if not sig_lines and not test_names and not (verify_cmd or "").strip():
        return ""

    lines = ["[TARGET INTERFACE CONTRACT (0-token AST — preserve signatures unless task says otherwise)]"]
    lines.extend(sig_lines[:40])
    if test_names:
        lines.append(f"- Existing tests ({pytest_target}): {', '.join(test_names)}")
    if (verify_cmd or "").strip():
        lines.append(f"- Host verify command: {verify_cmd.strip()}")
    text = "\n".join(lines)
    return (text[: max_chars - 1].rstrip() + "…") if len(text) > max_chars else text


def codex_launcher() -> list[str]:
    return rds_profile.codex_executable()


def scratch_parent(repo: Path) -> Path:
    for candidate in (Path(tempfile.gettempdir()).resolve(), repo.parent, Path.home().resolve()):
        if not candidate.is_relative_to(repo):
            return candidate
    raise ValueError("no temporary directory outside --repo")


def repo_relative(repo: Path, paths: list[str]) -> list[str]:
    result = []
    for name in paths:
        path = (repo / name).resolve()
        if path == repo or not path.is_relative_to(repo):
            raise ValueError(f"expected a file or subdirectory inside --repo: {name}")
        result.append(path.relative_to(repo).as_posix())
    return result


def resolve_skill_files(skill_names: list[str]) -> list[tuple[str, list[Path]]]:
    resolved: list[tuple[str, list[Path]]] = []
    for raw_name in skill_names:
        name = raw_name.strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValueError(f"invalid skill name (expected bare identifier): {raw_name!r}")
        sdir = next((d / name for d in (SKILLS_DIR, FALLBACK_SKILLS_DIR) if (d / name / "SKILL.md").is_file()), None)
        if sdir is None:
            raise ValueError(f"unknown skill: {name}")
        rels = ["SKILL.md"]
        trig = sdir / "triggers.json"
        if trig.is_file():
            try:
                must_read = json.loads(trig.read_text(encoding="utf-8-sig")).get("must_read", [])
                for rel in must_read:
                    if isinstance(rel, str) and rel not in rels:
                        rels.append(rel)
            except (OSError, ValueError):
                pass
        files = [sdir / rel for rel in rels if (sdir / rel).is_file()]
        for extra in rds_profile.skill_extra_refs(name):
            if extra not in files:
                files.append(extra)
        resolved.append((name, files))
    return resolved


MUST_READ_INLINE_CHAR_CAP = 12288


def _summarize_reference(path: Path, text: str, max_chars: int = 2400) -> str:
    """Summarize an oversized reference at heading/line boundaries without mid-sentence truncation."""
    summary_lines: list[str] = []
    used = 0
    need_lead = True
    in_fence = False
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not s:
            continue
        is_heading = s.startswith("#")
        if is_heading or need_lead:
            if used + len(s) + 1 > max_chars:
                break
            summary_lines.append(s)
            used += len(s) + 1
            need_lead = is_heading
    header = f"--- {path.name} (summary; full {len(text)} chars on demand: {path.as_posix()}) ---"
    return f"{header}\n" + "\n".join(summary_lines) if summary_lines else header


def build_skill_bundle(skill_names: list[str]) -> str:
    if not skill_names:
        return ""
    blocks = []
    for name, files in resolve_skill_files(skill_names):
        parts = [
            f"[MANDATORY SKILL CONTRACT: {name}]",
            "Follow every rule below strictly. Write verbose logs/diffs to disk and return a concise structured gist (<=15 lines: files changed, exact metrics/checks, blockers).",
        ]
        for path in files:
            text = path.read_text(encoding="utf-8-sig").strip()
            if path.name != "SKILL.md" and len(text) > MUST_READ_INLINE_CHAR_CAP:
                parts.append(_summarize_reference(path, text))
            else:
                parts.append(f"--- {path.name} ---\n{text}")
        blocks.append("\n\n".join(parts))
    return "\n\n".join(blocks)


def _tex_targets(repo: Path, allow: list[str]) -> list[Path]:
    found: list[Path] = []
    for rel in allow:
        p = repo / rel
        if p.is_file() and p.suffix == ".tex":
            found.append(p)
        elif p.is_dir():
            found.extend(sorted(p.rglob("*.tex")))
    return list(dict.fromkeys(found))


def _verdict_text(verdict: str, changed: int | None, checks: dict, report: Path) -> str:
    def status(name: str) -> str:
        check = checks.get(name, {})
        return "skipped" if check.get("skipped") else {True: "ok", False: "failed"}.get(check.get("ok"), "not run")

    return "\n".join((
        f"Verdict: {verdict}",
        f"Changed: {changed if changed is not None else 'not measured'}",
        f"Pytest: {status('pytest')}",
        f"Hygiene: {status('hygiene')}",
        f"Report: {report}",
    ))


def print_verdict(verdict: str, changed: int | None, checks: dict, report: Path) -> None:
    print(_verdict_text(verdict, changed, checks, report))


def _worker_env() -> dict[str, str]:
    py_dir = str(Path(sys.executable).resolve().parent)
    cur_path = os.environ.get("PATH", "")
    return dict(
        os.environ,
        PYTHONDONTWRITEBYTECODE="1",
        PATH=f"{py_dir}{os.pathsep}{cur_path}" if cur_path else py_dir,
    )


def _session_root(args: argparse.Namespace) -> Path:
    explicit = getattr(args, "session_dir", None)
    if explicit:
        return Path(explicit).expanduser().resolve()
    env_dir = os.environ.get("RDS_DELEGATE_SESSION_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".cache" / "rds" / "delegate_sessions").resolve()


def _session_path(root: Path, task_id: str) -> Path:
    if not task_id or not re.fullmatch(r"[A-Za-z0-9_.-]+", task_id):
        raise ValueError(f"invalid --task-id for session: {task_id!r}")
    return root / task_id


def _py_cmd(script: Path, *extra: str) -> list[str]:
    return [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(script), *extra]


def _worker_options() -> dict:
    return {"capture_output": True, "encoding": "utf-8", "errors": "replace", "env": _worker_env(), **_WIN_KW}


def _compose_prompt(
    repo: Path, allow: list[str], protect: list[str], *, write: bool,
    no_sandbox_note: bool, no_contract: bool, skip_pytest: bool, pytest_target: str,
    verify_cmd: str, skill_bundle: str, body: str,
) -> str:
    parts: list[str] = []
    if write and not no_sandbox_note:
        parts.append(build_sandbox_note(allow, protect))
    if write and not no_contract:
        contract = build_interface_contract(repo, allow, pytest_target="" if skip_pytest else pytest_target, verify_cmd=verify_cmd)
        if contract:
            parts.append(contract)
    if skill_bundle:
        parts.append(skill_bundle)
    if body:
        parts.append(body)
    return "\n\n".join(parts)


def _run_layout_audit(repo: Path, tex_files: list[Path], venue: str, prose_snap: Path | None, timeout: int, options: dict) -> dict:
    cmd = _py_cmd(LAYOUT_AUDIT, str(repo), "--tex", *[str(p) for p in tex_files], "--venue", venue)
    if prose_snap and prose_snap.is_file():
        cmd += ["--verify-prose", str(prose_snap)]
    return _check_output(subprocess.run(cmd, timeout=timeout, **options))


def session_begin(args: argparse.Namespace) -> int:
    if not args.repo or not args.task_id or not args.allow:
        raise ValueError("--session-begin requires --repo, --task-id, and --allow")
    repo = args.repo.resolve(strict=True)
    allow, protect = repo_relative(repo, args.allow or []), repo_relative(repo, args.protect or [])
    skill_names = [s.strip() for s in (getattr(args, "skill", None) or []) if isinstance(s, str) and s.strip()]
    resolved_model = rds_profile.role_model(args.model, skill=skill_names[0] if skill_names else "")
    skill_bundle = build_skill_bundle(skill_names)
    sdir = _session_path(_session_root(args), args.task_id)
    if sdir.exists():
        if not getattr(args, "force", False):
            raise ValueError(f"delegate session already active for {args.task_id}: {sdir} (accept, abort, or pass --force)")
        shutil.rmtree(sdir)
    sdir.mkdir(parents=True, exist_ok=True)
    baseline, prose_snap, prompt_out = sdir / "baseline.json", sdir / "prose_snap.json", sdir / "prompt.md"
    options = _worker_options()
    saved = subprocess.run(_py_cmd(GATE, "--repo-root", str(repo), "--snapshot-out", str(baseline), "--protect", *protect), **options)
    if saved.returncode:
        shutil.rmtree(sdir, ignore_errors=True)
        raise RuntimeError(saved.stderr.strip() or saved.stdout.strip() or "snapshot failed")
    tex_files = _tex_targets(repo, allow) if ("latex-typeset" in skill_names and LAYOUT_AUDIT.is_file()) else []
    if tex_files:
        snapped = subprocess.run(_py_cmd(LAYOUT_AUDIT, str(repo), "--tex", *[str(p) for p in tex_files], "--snapshot-prose", str(prose_snap)), **options)
        if snapped.returncode:
            shutil.rmtree(sdir, ignore_errors=True)
            raise RuntimeError(snapped.stderr.strip() or snapped.stdout.strip() or "prose snapshot failed")
    body = args.prompt_file.read_text(encoding="utf-8-sig") if args.prompt_file else ""
    composed = _compose_prompt(
        repo, allow, protect, write=True, no_sandbox_note=args.no_sandbox_note,
        no_contract=getattr(args, "no_contract", False), skip_pytest=args.skip_pytest,
        pytest_target=args.pytest_target, verify_cmd=getattr(args, "verify_cmd", None) or "",
        skill_bundle=skill_bundle, body=body,
    )
    prompt_out.write_text(composed + "\n", encoding="utf-8")
    meta = {
        "task_id": args.task_id, "repo": str(repo), "allow": allow, "protect": protect,
        "model": resolved_model, "skills": skill_names, "pytest_target": args.pytest_target,
        "skip_pytest": bool(args.skip_pytest), "ledger": str(args.ledger.resolve()) if args.ledger else "",
        "out_report": str(args.out_report.resolve()) if args.out_report else "",
        "verify_cmd": getattr(args, "verify_cmd", None) or "", "venue": getattr(args, "venue", "arxiv"),
        "tex_files": [str(p) for p in tex_files], "baseline": str(baseline),
        "prose_snap": str(prose_snap) if prose_snap.is_file() else "", "prompt_file": str(prompt_out),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    (sdir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _claim_worker_scope(repo, args.task_id, allow)
    print(json.dumps({
        "status": "ACTIVE", "task_id": args.task_id, "session_dir": str(sdir),
        "baseline": str(baseline), "prompt_file": str(prompt_out),
        "allow": allow, "protect": protect, "model": resolved_model,
    }, ensure_ascii=False, indent=2))
    return 0


def session_accept(args: argparse.Namespace) -> int:
    if not args.task_id:
        raise ValueError("--session-accept requires --task-id")
    root = _session_root(args)
    sdir = _session_path(root, args.task_id)
    meta_path = sdir / "meta.json"
    if not meta_path.is_file():
        raise ValueError(f"no active delegate session for {args.task_id} under {root}")
    meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
    repo = Path(meta["repo"]).resolve(strict=True)
    allow = list(meta["allow"])
    skill_names = list(meta.get("skills") or [])
    baseline = Path(meta["baseline"])
    prose_snap = Path(meta["prose_snap"]) if meta.get("prose_snap") else None
    ledger = str(args.ledger.resolve()) if args.ledger else meta.get("ledger", "")
    explicit_ev = (
        Path(args.evidence).resolve() if getattr(args, "evidence", None)
        else (Path(meta["out_report"]).resolve() if meta.get("out_report") else None)
    )
    if explicit_ev is not None:
        evidence = explicit_ev
    else:
        durable_dir = (Path(ledger).parent / "delegate_evidence") if ledger else (root / "_accepted")
        durable_dir.mkdir(parents=True, exist_ok=True)
        evidence = (durable_dir / f"{meta['task_id']}.md").resolve()
        session_ev = sdir / "evidence.md"
        if session_ev.is_file():
            shutil.copy2(session_ev, evidence)
        elif not evidence.is_file():
            evidence.write_text(
                f"# Delegate Session Evidence: {meta['task_id']}\n\n"
                f"- Model: `{meta['model']}`\n"
                f"- Repo: `{repo}`\n"
                f"- Allow: `{', '.join(allow)}`\n"
                f"- Accepted at: `{datetime.now(timezone.utc).isoformat(timespec='seconds')}`\n"
                f"- Verification: deterministic host acceptance (`accept_worker_deliverable.py`)\n",
                encoding="utf-8",
            )
    options = _worker_options()
    extra_checks: dict[str, dict] = {}
    skill_gate_ok = True
    prev_tex = [Path(p) for p in meta.get("tex_files") or []]
    post_tex = sorted(set(prev_tex) | set(_tex_targets(repo, allow))) if "latex-typeset" in skill_names else []
    if post_tex and LAYOUT_AUDIT.is_file():
        extra_checks["skill_gate"] = _run_layout_audit(repo, post_tex, meta.get("venue", "arxiv"), prose_snap, args.timeout, options)
        skill_gate_ok = bool(extra_checks["skill_gate"]["ok"])
    verify_cmd_ok = True
    verify_cmd = getattr(args, "verify_cmd", None) or meta.get("verify_cmd") or ""
    if verify_cmd:
        verified = subprocess.run(verify_cmd, shell=True, cwd=repo, timeout=args.timeout, **options)
        extra_checks["verify_cmd"] = _check_output(verified)
        if verified.returncode:
            verify_cmd_ok = False
    gate = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(GATE), "--repo-root", str(repo)]
    acceptance = gate + [
        "--baseline", str(baseline), "--task-id", meta["task_id"], "--model", meta["model"],
        "--allow", *allow, "--pytest-target", meta.get("pytest_target", "tests"), "--evidence", str(evidence),
    ]
    if meta.get("skip_pytest") or args.skip_pytest:
        acceptance += ["--skip-pytest"]
    if ledger and skill_gate_ok and verify_cmd_ok:
        acceptance += ["--ledger", ledger]
    claim = (getattr(args, "worker_claim", None) or "").strip()
    if claim:
        acceptance += ["--worker-claim", claim]
    accepted = subprocess.run(acceptance, timeout=args.timeout, **options)
    try:
        result = json.loads(accepted.stdout)
    except ValueError as exc:
        raise RuntimeError(accepted.stderr.strip() or "acceptance returned no verdict") from exc
    checks = {**result["checks"], **extra_checks}
    failure_modes = list(result["failure_modes"])
    if not skill_gate_ok:
        failure_modes.append("skill_gate_failed")
    if not verify_cmd_ok:
        failure_modes.append("verify_cmd_failed")
    failure_modes = list(dict.fromkeys(failure_modes))
    overall_verdict = result["verdict"] if (skill_gate_ok and verify_cmd_ok) else "REJECTED"
    if ledger and not (skill_gate_ok and verify_cmd_ok):
        row = {**result, "verdict": overall_verdict, "failure_modes": failure_modes, "checks": checks}
        _append_ledger(Path(ledger), json.dumps(row, ensure_ascii=False) + "\n")
    failures = ", ".join(failure_modes)
    verdict = overall_verdict + (f" ({failures})" if failures else "")
    print_verdict(verdict, len(checks["scope"]["changed"]), checks, evidence)
    if not skill_gate_ok:
        print("SkillGate: failed")
    if not verify_cmd_ok:
        print("VerifyCmd: failed")
    ok = accepted.returncode == 0 and overall_verdict == "ACCEPTED"
    if ok and not getattr(args, "keep_session", False):
        shutil.rmtree(sdir, ignore_errors=True)
        _release_worker_scope(repo, meta["task_id"])
    elif not ok:
        print(f"Session retained for follow-up fixes: {sdir}")
    return 0 if ok else 1


def session_list(args: argparse.Namespace) -> int:
    root = _session_root(args)
    items = []
    if root.is_dir():
        for meta_path in sorted(root.glob("*/meta.json")):
            try:
                m = json.loads(meta_path.read_text(encoding="utf-8-sig"))
                items.append({
                    "task_id": m.get("task_id", meta_path.parent.name),
                    "repo": m.get("repo", ""),
                    "created_at": m.get("created_at", ""),
                    "allow": m.get("allow", []),
                    "protect": m.get("protect", []),
                    "model": m.get("model", ""),
                })
            except (OSError, ValueError):
                continue
    print(json.dumps(items, ensure_ascii=False, indent=2))
    return 0


def session_abort(args: argparse.Namespace) -> int:
    if not args.task_id:
        raise ValueError("--session-abort requires --task-id")
    root = _session_root(args)
    sdir = _session_path(root, args.task_id)
    if not sdir.exists():
        raise ValueError(f"no active delegate session for {args.task_id} under {root}")
    try:
        meta = json.loads((sdir / "meta.json").read_text(encoding="utf-8-sig"))
        if meta.get("repo"):
            _release_worker_scope(Path(meta["repo"]), meta.get("task_id", args.task_id))
    except (OSError, ValueError):
        pass
    shutil.rmtree(sdir)
    print(f"ABORTED {args.task_id}")
    return 0


def _append_ledger(ledger: Path, rows: str) -> None:
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(rows)


def _retry_feedback(round_number: int, max_rounds: int, failures: str, checks: dict) -> str:
    details = []
    for name in ("pytest", "verify_cmd", "code_quality", "skill_gate", "targets", "hygiene", "wrappers"):
        check = checks.get(name, {})
        if check.get("ok") is False:
            detail = check.get("summary_tail") or check.get("output") or json.dumps(check, ensure_ascii=False)
            details.append(f"{name}: {detail}")
    limit = 2400 // max(1, len(details))
    diagnostics = "\n".join(detail[:limit - 1] for detail in details)[:2400]
    return (
        f"\n\n[HOST VERIFICATION FAILED — ROUND {round_number}/{max_rounds}; FIX IN PLACE WITHIN ALLOWED SCOPE]\n"
        f"Failure modes: {failures}\nDiagnostics:\n{diagnostics}"
    )


def _check_output(result: subprocess.CompletedProcess) -> dict:
    output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part)
    return {"ok": result.returncode == 0, "returncode": result.returncode, "output": output[-2400:]}


def dispatch(
    args: argparse.Namespace, runner=subprocess.run, *,
    stdout: StringIO | None = None, artifacts: Path | None = None,
) -> int:
    """Run the real acceptance gate. ``runner`` replaces only the Codex subprocess."""
    repo = args.repo.resolve(strict=True)
    allow, protect = repo_relative(repo, args.allow or []), repo_relative(repo, args.protect or [])
    write = args.sandbox == "workspace-write"
    boost = rds_profile.active_gpt_boost()
    profile_effort = rds_profile.profile_str("default_effort", "high").strip() or "high"
    effective_effort = args.effort or boost.get("effort") or profile_effort
    max_rounds = getattr(args, "max_rounds", None)
    if max_rounds is None:
        profile_rounds = max(1, rds_profile.profile_int("default_max_rounds", 1))
        max_rounds = boost.get("max_rounds", profile_rounds) if write else 1
    if max_rounds < 1:
        raise ValueError("--max-rounds must be at least 1")
    exclude = repo_relative(repo, getattr(args, "exclude", []))
    shared_baseline = getattr(args, "shared_baseline", None)
    skill_names = [s.strip() for s in (getattr(args, "skill", None) or []) if isinstance(s, str) and s.strip()]
    primary_skill = skill_names[0] if skill_names else ""
    resolved_model = rds_profile.role_model(args.model, skill=primary_skill)
    skill_bundle = build_skill_bundle(skill_names)
    verify_cmd = getattr(args, "verify_cmd", None)
    venue = getattr(args, "venue", "arxiv")
    parent = scratch_parent(repo)
    scratch_dir = (nullcontext(parent / f"dispatch-gpt-{uuid4().hex}") if args.dry_run
                   else tempfile.TemporaryDirectory(prefix="dispatch-gpt-", dir=parent))
    with scratch_dir as tmp:
        scratch = Path(tmp)
        baseline = shared_baseline.resolve() if shared_baseline is not None else scratch / "baseline.json"
        if write and not args.dry_run and shared_baseline is not None and not baseline.is_file():
            raise ValueError(f"--shared-baseline does not exist: {baseline}")
        prose_snap = scratch / "prose_snap.json"
        staged_report = scratch / "report.md"
        report = args.out_report.resolve() if args.out_report else scratch.with_suffix(".md")
        ledger = args.ledger.resolve() if args.ledger else None
        ledger_target = artifacts / "ledger.jsonl" if artifacts is not None and ledger else ledger
        report_target = artifacts / "report.md" if artifacts is not None else report
        if report in (args.prompt_file.resolve(), ledger):
            raise ValueError("--out-report must differ from --prompt-file and --ledger")
        if shared_baseline is not None and baseline in (report, ledger):
            raise ValueError("--shared-baseline must differ from --out-report and --ledger")
        protected_paths = {(repo / p).resolve() for p in protect}
        if any(
            report == pp or report.is_relative_to(pp) or (report.exists() and pp.exists() and os.path.samefile(report, pp))
            for pp in protected_paths
        ):
            raise ValueError(f"--out-report cannot overwrite protected path: {report}")

        active_backend = rds_profile.detect_provider_backend()
        codex = rds_profile.build_codex_exec_cmd(
            cwd=repo,
            model=resolved_model,
            effort=effective_effort,
            sandbox=args.sandbox,
            out_file=staged_report,
            ephemeral=not write,
            backend=active_backend,
        )
        if codex and active_backend in ("magpie", "codex"):
            launcher = codex_launcher()
            exec_idx = codex.index("exec")
            codex = [*launcher, *codex[exec_idx:]]
        gate = _py_cmd(GATE, "--repo-root", str(repo))
        snapshot = gate + ["--snapshot-out", str(baseline), "--protect", *protect]
        acceptance = gate + ["--baseline", str(baseline), "--task-id", args.task_id, "--model", resolved_model,
                             "--allow", *allow, "--pytest-target", args.pytest_target, "--evidence", str(report)]
        if args.skip_pytest:
            acceptance += ["--skip-pytest"]
        if exclude:
            acceptance += ["--exclude", *exclude]
        if shared_baseline is not None and protect:
            acceptance += ["--protect", *protect]
        ledger_args = ["--ledger", str(ledger_target)] if ledger_target else []
        if args.dry_run:
            print(json.dumps({"codex": codex, "acceptance": acceptance + ledger_args if write else None,
                              "report": str(report), "skills": skill_names, "verify_cmd": verify_cmd,
                              "max_rounds": max_rounds}, ensure_ascii=False, indent=2), file=stdout)
            return 0

        prompt = _compose_prompt(
            repo, allow, protect, write=write, no_sandbox_note=args.no_sandbox_note,
            no_contract=getattr(args, "no_contract", False), skip_pytest=args.skip_pytest,
            pytest_target=args.pytest_target, verify_cmd=verify_cmd or "",
            skill_bundle=skill_bundle, body=args.prompt_file.read_text(encoding="utf-8-sig"),
        )
        options = _worker_options()
        tex_files = _tex_targets(repo, allow) if (write and "latex-typeset" in skill_names and LAYOUT_AUDIT.is_file()) else []
        worker_ok = False
        publish_ok = False
        claimed = False
        try:
            if write:
                _claim_worker_scope(repo, args.task_id, allow)
                claimed = True
                if shared_baseline is None:
                    saved = subprocess.run(snapshot, **options)
                    if saved.returncode:
                        raise RuntimeError(saved.stderr.strip() or saved.stdout.strip() or "snapshot failed")
                if tex_files:
                    snapped = subprocess.run(_py_cmd(LAYOUT_AUDIT, str(repo), "--tex", *[str(p) for p in tex_files], "--snapshot-prose", str(prose_snap)), **options)
                    if snapped.returncode:
                        raise RuntimeError(snapped.stderr.strip() or snapped.stdout.strip() or "prose snapshot failed")
            feedback = ""
            for round_number in range(1, max_rounds + 1):
                staged_report.unlink(missing_ok=True)
                worker = rds_profile.run_agent_exec(
                    codex, prompt=prompt + feedback, cwd=repo, model=resolved_model,
                    effort=effective_effort, sandbox=args.sandbox, out_file=staged_report,
                    timeout=args.timeout, runner=runner, backend=active_backend, **options,
                )
                report_text = staged_report.read_text(encoding="utf-8-sig") if staged_report.is_file() else None
                if worker.returncode or report_text is None:
                    detail = (worker.stderr or "").strip().splitlines()
                    raise RuntimeError(f"Codex exit {worker.returncode}. " + (detail[-1] if detail else "No usable worker report"))
                worker_ok = True
                extra_checks = {}
                post_tex_files = (sorted(set(tex_files) | set(_tex_targets(repo, allow))) if write and "latex-typeset" in skill_names else [])
                if post_tex_files and LAYOUT_AUDIT.is_file():
                    extra_checks["skill_gate"] = _run_layout_audit(repo, post_tex_files, venue, prose_snap, args.timeout, options)
                if verify_cmd:
                    verified = subprocess.run(verify_cmd, shell=True, cwd=repo, timeout=args.timeout, **options)
                    extra_checks["verify_cmd"] = _check_output(verified)
                failed_checks = [name for name, check in extra_checks.items() if not check["ok"]]
                if not write:
                    publish_ok = not failed_checks
                    print(f"Report: {report}", file=stdout)
                    print("Summary: " + " ".join(report_text.split())[:240] if publish_ok else "VerifyCmd: failed",
                          file=stdout)
                    return 0 if publish_ok else 1

                final_round = round_number == max_rounds
                gate_ledger = ledger_args if final_round and not failed_checks else []
                command = acceptance + gate_ledger
                blocked = re.search(
                    r"^\s*(?:(?:worker[- ]claim|verdict|status)\s*:\s*)(BLOCKED|FAILED|ABORTED)\b|^\s*(BLOCKED)\s*$",
                    report_text,
                    re.IGNORECASE | re.MULTILINE,
                )
                claim = re.search(r"^\s*(?:(?:worker[- ]claim|verdict|status)\s*:\s*)?(PASS|DONE|SUPPORTED|FIXED|OK)\s*$",
                                  report_text, re.IGNORECASE | re.MULTILINE)
                if blocked:
                    command += ["--worker-claim", (blocked[1] or blocked[2]).upper()]
                elif claim:
                    command += ["--worker-claim", claim[1]]
                accepted = subprocess.run(command, timeout=args.timeout, **options)
                try:
                    result = json.loads(accepted.stdout)
                except ValueError as exc:
                    raise RuntimeError(accepted.stderr.strip() or "acceptance returned no verdict") from exc
                checks = {**result["checks"], **extra_checks}
                extra_modes = [*(f"{n}_failed" for n in failed_checks)]
                if blocked:
                    extra_modes.append("worker_blocked")
                failure_modes = list(dict.fromkeys([*result["failure_modes"], *extra_modes]))
                overall_verdict = "REJECTED" if (failed_checks or blocked) else result["verdict"]
                publish_ok = accepted.returncode == 0 and overall_verdict == "ACCEPTED"
                failures = ", ".join(failure_modes)
                unsafe = {"scope_creep", "test_tampering"}.intersection(failure_modes)
                if not final_round and overall_verdict == "REJECTED" and not unsafe:
                    feedback = _retry_feedback(round_number, max_rounds, failures, checks)
                    continue
                if ledger_target and not gate_ledger:
                    row = {**result, "verdict": overall_verdict, "failure_modes": failure_modes, "checks": checks}
                    _append_ledger(ledger_target, json.dumps(row, ensure_ascii=False) + "\n")
                verdict = overall_verdict + (f" ({failures})" if failures else "")
                changed = len(checks["scope"]["changed"])
                if stdout is None:
                    print_verdict(verdict, changed, checks, report)
                else:
                    print(_verdict_text(verdict, changed, checks, report), file=stdout)
                if "skill_gate" in failed_checks:
                    print("SkillGate: failed", file=stdout)
                if "verify_cmd" in failed_checks:
                    print("VerifyCmd: failed", file=stdout)
                return 0 if publish_ok else 1
            raise RuntimeError("worker attempts exhausted without a verdict")
        finally:
            if write and claimed:
                _release_worker_scope(repo, args.task_id)
            # Publish only after acceptance, keeping dispatcher writes outside the diff, and never clobber an existing report on failure/rejection.
            if staged_report.is_file() and ((worker_ok and publish_ok) or not report.exists()):
                report_target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(staged_report, report_target)


def _parallel_jobs(args: argparse.Namespace) -> list[argparse.Namespace]:
    manifest = Path(args.parallel).resolve()
    document = json.loads(manifest.read_text(encoding="utf-8-sig"))
    defaults = document if isinstance(document, dict) else {}
    raw_jobs = defaults.get("jobs") if isinstance(document, dict) else document
    if not isinstance(raw_jobs, list):
        raise ValueError("--parallel expects a list of jobs or an object with a jobs list")

    jobs = []
    inherited = ("effort", "max_rounds", "model", "timeout", "pytest_target", "skip_pytest",
                 "skill", "verify_cmd", "venue", "no_contract", "no_sandbox_note")
    for index, raw in enumerate(raw_jobs, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"parallel job {index} must be an object")
        task_id = raw.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError(f"parallel job {index} requires task_id")
        repo_path = raw.get("repo") or defaults.get("repo")
        prompt_file = raw.get("prompt_file")
        ledger = raw.get("ledger", defaults.get("ledger"))
        report = raw.get("out_report")
        for key, value in (("repo", repo_path), ("prompt_file", prompt_file), ("ledger", ledger), ("out_report", report)):
            if value is not None and not isinstance(value, str):
                raise ValueError(f"parallel job {task_id} {key} must be a path string")
        if repo_path:
            repo = (manifest.parent / Path(repo_path).expanduser()).resolve(strict=True)
        elif args.repo:
            repo = args.repo.resolve(strict=True)
        else:
            raise ValueError(f"parallel job {task_id} requires a repo")
        if not repo.is_dir():
            raise ValueError(f"parallel job {task_id} repo must be a directory")

        paths = {}
        path_defaults = {"allow": [], "protect": args.protect, "exclude": args.exclude}
        for key, default in path_defaults.items():
            values = raw.get(key, defaults.get(key, default) if key != "allow" else default)
            if not isinstance(values, list) or any(not isinstance(p, str) or not p.strip() for p in values):
                raise ValueError(f"parallel job {task_id} {key} must be a list of paths")
            paths[key] = repo_relative(repo, values)
        sandbox = raw.get("sandbox", "workspace-write" if paths["allow"] else "read-only")
        if sandbox not in ("workspace-write", "read-only") or (sandbox == "workspace-write" and not paths["allow"]):
            raise ValueError(f"parallel job {task_id} requires a valid sandbox and allow paths for workspace-write")

        inline_prompt = raw.get("prompt")
        if not prompt_file and not isinstance(inline_prompt, str):
            raise ValueError(f"parallel job {task_id} requires prompt_file or an inline prompt string")
        prompt_path = (manifest.parent / Path(prompt_file).expanduser()).resolve(strict=True) if prompt_file else None
        if prompt_path is not None and not prompt_path.is_file():
            raise ValueError(f"parallel job {task_id} prompt_file must be a file")

        ledger_path = (manifest.parent / Path(ledger).expanduser()).resolve() if ledger else None
        if "ledger" not in raw and "ledger" not in defaults:
            ledger_path = args.ledger.resolve() if args.ledger else None
        report_path = ((manifest.parent / Path(report).expanduser()).resolve() if report
                       else scratch_parent(repo) / f"dispatch-gpt-{uuid4().hex}.md")
        settings = {key: raw.get(key, defaults.get(key, getattr(args, key))) for key in inherited}
        rounds = settings["max_rounds"]
        if rounds is not None and (type(rounds) is not int or rounds < 1):
            raise ValueError(f"parallel job {task_id} max_rounds must be an integer of at least 1")
        jobs.append(argparse.Namespace(
            repo=repo, task_id=task_id, sandbox=sandbox, prompt_file=prompt_path, inline_prompt=inline_prompt,
            ledger=ledger_path, out_report=report_path, dry_run=args.dry_run, **paths, **settings,
        ))
    return jobs


def _parallel_write_groups(jobs: list[argparse.Namespace]) -> dict[Path, list[argparse.Namespace]]:
    writers = {}
    scopes = {}
    task_ids = set()
    reports = set()
    ledgers = {job.ledger for job in jobs}
    for job in jobs:
        key = (job.repo, job.task_id)
        if key in task_ids:
            raise ValueError(f"duplicate parallel task_id on the same repo: {job.task_id}")
        task_ids.add(key)
        if job.out_report in reports or job.out_report in ledgers:
            raise ValueError(f"parallel out_report must be unique and differ from ledgers: {job.out_report}")
        reports.add(job.out_report)
        if job.sandbox != "workspace-write":
            continue
        repo_scopes = scopes.setdefault(job.repo, [])
        job_scopes = [os.path.normcase(path).replace("\\", "/") for path in job.allow]
        for path in job_scopes:
            for other_path, other_id in repo_scopes:
                if path == other_path or path.startswith(other_path + "/") or other_path.startswith(path + "/"):
                    raise ValueError(f"overlapping parallel write scopes on {job.repo}: "
                                     f"{other_id} ({other_path}) and {job.task_id} ({path})")
        repo_scopes.extend((path, job.task_id) for path in job_scopes)
        writers.setdefault(job.repo, []).append(job)
    return writers


def dispatch_parallel(args, runner=subprocess.run) -> int:
    jobs = _parallel_jobs(args)
    writers = _parallel_write_groups(jobs)
    profile_parallel = max(1, rds_profile.profile_int("default_max_parallel", 4))
    max_parallel = args.max_parallel or rds_profile.active_gpt_boost().get("max_parallel", profile_parallel)
    if max_parallel < 1:
        raise ValueError("--max-parallel must be at least 1")
    repos = {job.repo for job in jobs} or {Path.cwd()}
    parents = (scratch_parent(repo) for repo in sorted(repos))
    parent = next((p for p in parents if all(not p.is_relative_to(repo) for repo in repos)), None)
    if parent is None:
        raise ValueError("no temporary directory outside parallel repositories")
    scratch_dir = (nullcontext(parent / f"dispatch-batch-{uuid4().hex}") if args.dry_run
                   else tempfile.TemporaryDirectory(prefix="dispatch-batch-", dir=parent))
    with scratch_dir as tmp:
        scratch = Path(tmp)
        options = {"capture_output": True, "encoding": "utf-8", "errors": "replace", "env": _worker_env(), **_WIN_KW}
        for index, (repo, group) in enumerate(writers.items()):
            baseline = scratch / f"baseline-{index}.json"
            protect = list(dict.fromkeys(path for job in group for path in job.protect))
            if not args.dry_run:
                snapshot = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(GATE),
                            "--repo-root", str(repo), "--snapshot-out", str(baseline), "--protect", *protect]
                saved = subprocess.run(snapshot, **options)
                if saved.returncode:
                    raise RuntimeError(saved.stderr.strip() or saved.stdout.strip() or "parallel snapshot failed")
            for job in group:
                job.shared_baseline = baseline
                job.protect = protect
                siblings = [path for other in group if other is not job for path in other.allow]
                job.exclude = list(dict.fromkeys([*job.exclude, *siblings]))

        for index, job in enumerate(jobs):
            if job.prompt_file is None:
                job.prompt_file = scratch / f"prompt-{index}.md"
                if not args.dry_run:
                    job.prompt_file.write_text(job.inline_prompt, encoding="utf-8")

        def run_job(item: tuple[int, argparse.Namespace]) -> dict:
            index, job = item
            stdout = StringIO()
            stderr = ""
            try:
                rc = dispatch(job, runner, stdout=stdout, artifacts=scratch / str(index))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                rc = 1
                stderr = f"dispatch_gpt: {exc}\n"
            return {"task_id": job.task_id, "returncode": rc, "ok": rc == 0,
                    "stdout": stdout.getvalue(), "stderr": stderr}

        with ThreadPoolExecutor(max_workers=min(max_parallel, max(1, len(jobs)))) as pool:
            results = list(pool.map(run_job, enumerate(jobs)))

        # Publish after every gate finishes so dispatcher-generated files do not affect sibling checks.
        for index, (job, result) in enumerate(zip(jobs, results)):
            artifacts = scratch / str(index)
            staged_report, staged_ledger = artifacts / "report.md", artifacts / "ledger.jsonl"
            try:
                if staged_report.is_file():
                    job.out_report.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(staged_report, job.out_report)
                if staged_ledger.is_file():
                    _append_ledger(job.ledger, staged_ledger.read_text(encoding="utf-8"))
            except OSError as exc:
                result.update(returncode=1, ok=False, stderr=result["stderr"] + f"dispatch_gpt: {exc}\n")

    passed = sum(result["ok"] for result in results)
    all_ok = passed == len(jobs)
    print(json.dumps({"ok": all_ok, "total": len(jobs), "passed": passed,
                      "failed": len(jobs) - passed, "results": results}, ensure_ascii=False, allow_nan=False))
    return 0 if all_ok else 1


def main(argv: list[str] | None = None, *, runner=subprocess.run) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--session-begin", action="store_true",
                      help="snapshot repo and emit locked prompt for multi-turn delegated debugging")
    mode.add_argument("--session-accept", action="store_true",
                      help="verify and accept edits against an active --session-begin snapshot")
    mode.add_argument("--session-list", action="store_true", help="list active multi-turn delegate sessions")
    mode.add_argument("--session-abort", action="store_true", help="discard an active multi-turn delegate session")
    mode.add_argument("--parallel", type=Path, default=None, help="dispatch jobs from a JSON manifest concurrently")
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--task-id")
    parser.add_argument("--allow", nargs="+")
    parser.add_argument("--protect", nargs="*", default=[])
    parser.add_argument("--prompt-file", type=Path)
    parser.add_argument("--model", default="engineering-worker")
    parser.add_argument("--effort", default=None)
    parser.add_argument("--max-rounds", type=int, default=None,
                        help="max worker attempts on host verification failure (default 1, or profile default_max_rounds / opt-in gpt_boost)")
    parser.add_argument("--max-parallel", type=int, default=None, help="maximum concurrent parallel jobs")
    parser.add_argument("--exclude", nargs="*", default=[], help="paths ignored by scope/protected checks during parallel runs")
    parser.add_argument("--shared-baseline", type=Path, default=None, help="optional pre-captured baseline snapshot JSON")
    parser.add_argument("--sandbox", choices=("workspace-write", "read-only"), default="workspace-write")
    parser.add_argument("--no-sandbox-note", action="store_true", help="omit the Windows sandbox preamble")
    parser.add_argument("--no-contract", action="store_true", help="omit the 0-token AST interface contract summary")
    parser.add_argument("--pytest-target", default="tests")
    parser.add_argument("--skip-pytest", action="store_true")
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--out-report", type=Path)
    parser.add_argument("--skill", nargs="*", default=[], help="inline skill contract(s) and enforce skill gates")
    parser.add_argument("--verify-cmd", default=None, help="host-side verification command run after acceptance")
    parser.add_argument("--venue", default="arxiv", help="venue passed to layout_audit when latex-typeset is active")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--session-dir", type=Path, default=None, help="override delegate session storage directory")
    parser.add_argument("--worker-claim", default=None, help="optional worker claim (e.g. PASS) for --session-accept")
    parser.add_argument("--evidence", type=Path, default=None, help="evidence report path for --session-accept")
    parser.add_argument("--keep-session", action="store_true", help="keep session snapshot after ACCEPTED")
    parser.add_argument("--force", action="store_true", help="overwrite an existing active session on --session-begin")
    args = parser.parse_args(argv)
    try:
        if args.parallel is not None:
            return dispatch_parallel(args, runner)
        if args.session_list:
            return session_list(args)
        if args.session_abort:
            return session_abort(args)
        if args.session_begin:
            return session_begin(args)
        if args.session_accept:
            return session_accept(args)
        required = [("--repo", args.repo), ("--task-id", args.task_id), ("--prompt-file", args.prompt_file)]
        if args.sandbox != "read-only":
            required.insert(2, ("--allow", args.allow))
        missing = [f for f, v in required if not v]
        if missing:
            raise ValueError(f"required arguments for single-pass dispatch: {', '.join(missing)}")
        return dispatch(args, runner)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"dispatch_gpt: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
