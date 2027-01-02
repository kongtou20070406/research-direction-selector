"""Single-agent zero-history manuscript & code reviewer (`rds.doc.review`)."""
from __future__ import annotations
import argparse, hashlib, json, re, shutil, subprocess, sys, tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence
sys.dont_write_bytecode = True
from rds.doc import hygiene as _hygiene, ledger as _ledger, paper_basis as _paper_basis, tex_parse
from rds.kernel import fs as _fs, profile as _profile, state as _state
VALID_MODES: tuple[str, ...] = ("full", "prefix", "closeread", "rebuttal", "panel", "review", "freeze", "code-audit")
_VALID_VERDICTS = frozenset({"pass", "revise", "reject"})
_SKIP_CODE_DIRS = frozenset({".git", ".rds", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules", "build", "dist"})
_CODE_EXTS = frozenset({".py", ".cu", ".cuh", ".cpp", ".c", ".h", ".rs", ".ts", ".js", ".sh", ".ps1", ".yaml", ".yml", ".toml", ".json", ".lean"})
_ID_ENV_RE = re.compile(r"\\begin\{(acknowledgments?\*?|acknowledgements?\*?|icmlauthorlist)\}[\s\S]*?\\end\{\1\}", re.I)
_ID_CMD_ARGS: dict[str, int] = {
    "author": 1, "affil": 1, "affiliation": 1, "institute": 1, "address": 1, "email": 1, "thanks": 1,
    "icmlauthor": 2, "icmlaffiliation": 2, "icmlsetsymbol": 2, "icmlcorrespondingauthor": 2, "icmlconference": 1,
    "icmltitlerunning": 1, "icmlkeywords": 1, "conference": 1, "venue": 1, "acmConference": 3,
    "printAffiliationsAndNotice": 1, "acks": 1, "acknowledgments": 1, "acknowledgements": 1,
}
_ID_CMD_RE = re.compile(r"\\(" + "|".join(_ID_CMD_ARGS) + r")\*?(?![A-Za-z@])")
_MODE_DIRECTIVES: dict[str, str] = {
    "full": "Audit the full manuscript for fatal logical gaps, unproved claims, missing controls, and claim-evidence mismatches.",
    "prefix": "Read strictly left-to-right from Abstract through Introduction. Flag undefined forward references and premature claims.",
    "closeread": "Audit each section independently for symbol drift, notation collisions, and unverified quantitative statements.",
    "rebuttal": "Audit the rebuttal against reviewer critiques for evasive claims, dropped qualifiers, or unverified fixes.",
    "panel": "Perform a strict conference review covering soundness, novelty, evidence validity, and concrete Major/Minor blockers.",
    "review": "Perform a strict conference review covering soundness, novelty, evidence validity, and concrete Major/Minor blockers.",
    "freeze": "Final freeze gate: reject if ANY load-bearing claim lacks verified evidence, fails ledger locks, or has unresolved blockers.",
}
_clip = lambda val, limit: " ".join(str(val or "").split())[0:limit]
@contextmanager
def isolated_temp_dir(prefix: str = "rds_review_") -> Iterator[Path]:
    td = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield td
    finally:
        shutil.rmtree(td, ignore_errors=True)
def _repair_json_text(raw: str) -> str:
    return re.sub(r'(?<!\\)\\(?![\\/"bfnrtu])', r"\\\\", re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw.strip(), flags=re.I))
def extract_json_payload(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    slices, depth, start, in_str, esc = [], 0, -1, False, False
    for idx, ch in enumerate(text):
        if in_str:
            esc, in_str = (False, True) if esc else ((True, True) if ch == "\\" else (False, ch != '"'))
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            start = idx if depth == 0 else start
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                slices.append(text[start : idx + 1])
                start = -1
    for cand in (*sorted(slices, key=len, reverse=True), text):
        c = cand.strip()
        for attempt in (_repair_json_text(c), c):
            try:
                if isinstance(obj := json.loads(attempt, strict=False), dict):
                    return obj
            except ValueError:
                continue
    return None
def _anonymize_tex(text: str) -> str:
    work = _ID_ENV_RE.sub("", tex_parse.strip_tex_comments(tex_parse.strip_comment_and_verbatim_envs(text, include_comment=True, include_verbatim=False, preserve_newlines=True)))
    out, pos = [], 0
    for m in _ID_CMD_RE.finditer(work):
        if m.start() < pos:
            continue
        out.append(work[pos : m.start()])
        pos = tex_parse._skip_args(work, tex_parse._skip_options(work, m.end()), _ID_CMD_ARGS[m.group(1)])
    return "".join([*out, work[pos:]])
def collect_manuscript(target: Path, *, single_file: bool = False) -> dict[str, Any]:
    p = Path(target).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"Review target not found: {p}")
    is_tex = False
    if p.is_file():
        is_tex = p.suffix.lower() == ".tex"
        if is_tex and not single_file:
            loaded: set[Path] = set()
            text = tex_parse.expand_tex_inputs(p, root_dir=p.parent, loaded=loaded, strip_comments=True, mask_macros=False)
            sources = [f.name for f in sorted(loaded)]
        else:
            text, sources = p.read_text(encoding="utf-8-sig", errors="replace"), [p.name]
        base_dir = p.parent
    else:
        if (root_tex := tex_parse.resolve_main_tex(p, require_doc_root=False)) is not None:
            is_tex, loaded = True, set()
            text = tex_parse.expand_tex_inputs(root_tex, root_dir=p, loaded=loaded, strip_comments=True, mask_macros=False)
            sources = [f.relative_to(p).as_posix() for f in sorted(loaded) if f.is_relative_to(p)]
        else:
            md_files = sorted(f for f in p.glob("*.md") if _hygiene.is_auditable_human_relpath(f.name))
            text = "\n\n".join(f.read_text(encoding="utf-8-sig", errors="replace") for f in md_files)
            sources = [f.name for f in md_files]
        base_dir = p
    scrubbed = _hygiene.sanitize_text_for_cleanroom(_anonymize_tex(text) if is_tex else text, project_root=base_dir)
    digest, n16 = hashlib.sha256(scrubbed.encode("utf-8")).hexdigest(), 16
    return {"target": p, "base_dir": base_dir, "text": scrubbed, "sha256": digest, "sha16": digest[0:n16], "sources": sources}
def prepare_blank_bundle(target: Path, *, out_dir: Path | None = None, single_file: bool = False) -> dict[str, Any]:
    info = collect_manuscript(target, single_file=single_file)
    dest = Path(out_dir).expanduser().resolve() if out_dir is not None else Path(tempfile.mkdtemp(prefix="rds_bundle_"))
    dest.mkdir(parents=True, exist_ok=True)
    _fs.atomic_write_text(dest / "manuscript.tex", info["text"])
    manifest = {
        "schema": "rds.review_bundle.v1", "bundle_dir": str(dest), "manuscript_sha256": info["sha256"],
        "manuscript_sha16": info["sha16"], "sources": info["sources"], "chars": len(info["text"]),
    }
    _fs.atomic_write_json(dest / "bundle_manifest.json", manifest)
    return manifest
def prepare_code_bundle(code_paths: Sequence[Path], *, out_dir: Path, paper_target: Path | None = None) -> dict[str, Any]:
    (code_root := out_dir / "code").mkdir(parents=True, exist_ok=True)
    staged, missing, skipped, used_rels, hasher, max_bytes = [], [], [], set(), hashlib.sha256(), 256 * 1024
    for idx, raw_p in enumerate(code_paths, 1):
        raw_path = Path(raw_p).expanduser()
        if _fs.is_reparse_or_link(raw_path):
            continue
        p = raw_path.resolve()
        if not p.exists():
            missing.append(str(raw_p))
            continue
        items = [raw_path] if p.is_file() else sorted(f for f in p.rglob("*") if not _fs.is_reparse_or_link(f) and f.is_file() and f.suffix.lower() in _CODE_EXTS)
        base = raw_path.parent if p.is_file() else p
        for f in items:
            if _fs.is_reparse_or_link(f):
                continue
            rel = f.relative_to(base)
            if _SKIP_CODE_DIRS & set(rel.parts[:-1]):
                continue
            rel_s = rel.as_posix()
            if rel_s in used_rels:
                cand = f"{base.name}/{rel_s}" if base.name else f"src{idx:02d}/{rel_s}"
                rel_s = cand if cand not in used_rels else f"src{idx:02d}/{rel_s}"
            if f.stat().st_size > max_bytes:
                skipped.append(rel_s)
                continue
            cleaned, _ = _hygiene.scrub_bundle_bytes(f.read_bytes(), project_root=base.resolve())
            (dst := code_root / rel_s).parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(cleaned)
            used_rels.add(rel_s)
            staged.append(rel_s)
            hasher.update(rel_s.encode("utf-8") + b"\0" + cleaned + b"\0")
    paper_sha = ""
    if paper_target is not None and Path(paper_target).exists():
        minfo = collect_manuscript(Path(paper_target))
        _fs.atomic_write_text(out_dir / "paper.tex", minfo["text"])
        paper_sha = minfo["sha256"]
    return {
        "files": staged, "file_count": len(staged), "missing_paths": missing, "skipped_too_big": skipped,
        "code_sha256": hasher.hexdigest() if staged else "", "paper_sha256": paper_sha, "with_paper": bool(paper_sha),
    }
def call_reviewer_json(
    prompt: str, *, cwd: Path, model: str = "", effort: str = "high", out_file: Path | None = None,
    deadline_sec: int = 0, retries: int = 1, pure_reasoning: bool = False, runner: Any = None,
    llm_caller: Callable[..., tuple[bool, dict[str, Any] | None, str, str, str]] | None = None,
    validator: Callable[[dict[str, Any]], tuple[bool, str]] | None = None,
) -> tuple[bool, dict[str, Any] | None, str, str, str]:
    eff_model = _profile.role_model(model, skill="paper-write") if model else _profile.role_model("independent-reviewer", skill="paper-write")
    eff_out = out_file or (Path(cwd) / "review_raw.json")
    if llm_caller is not None:
        return llm_caller(prompt, cwd=cwd, model=eff_model, effort=effort, out_file=eff_out, pure_reasoning=pure_reasoning, runner=runner, validator=validator)
    if (hook := _state.DEFAULT_REGISTRAR.get_hook("dispatch_worker")) is None:
        return False, None, "", eff_model, "dispatch_worker hook not registered"
    last_raw, last_mdl, last_diag = "", eff_model, "empty_response"
    for attempt in range(max(1, int(retries) + 1)):
        kw: dict[str, Any] = {
            "repo": Path(cwd), "task_id": f"doc_review_{attempt}", "prompt": prompt, "model": eff_model,
            "effort": effort, "sandbox": "read-only", "pure_reasoning": pure_reasoning, "out_path": eff_out, "runner": runner,
        }
        if deadline_sec > 0:
            kw["timeout"] = int(deadline_sec)
        res = hook(**kw)
        last_mdl = str(res.get("model") or eff_model)
        last_raw = str(res.get("output") or res.get("response") or "")
        if not last_raw and eff_out.is_file():
            last_raw = eff_out.read_text(encoding="utf-8-sig", errors="replace")
        if not res.get("ok") and not last_raw:
            last_diag = str(res.get("error") or "worker_failed")
            continue
        if (parsed := extract_json_payload(last_raw)) is None:
            last_diag = "invalid_json"
            continue
        if validator is not None and not (v := validator(parsed))[0]:
            last_diag = v[1] or "schema_validation_failed"
            continue
        return True, parsed, last_raw, last_mdl, ("ok" if attempt == 0 else "recovered_on_retry")
    return False, None, last_raw, last_mdl, last_diag
def _build_review_prompt(mode: str, manuscript: str, *, venue: str, focus: str, ledger_ctx: str) -> str:
    schema_hint = (
        'Return STRICT JSON: {"verdict": "pass|revise|reject", "summary": str, '
        '"blockers": [{"severity": "critical|major|minor", "location": str, "issue": str, "fix": str}], '
        '"claim_evidence_matrix": [{"claim_id": str, "location": str, "proposition": str, '
        '"grounding": "G0|G1|G2|G3|G4", "verdict": "supported|qualifier_drifted|partial_evidence|unsupported"}], '
        '"ledger_verdicts": [{"id": str, "verdict": "still_open|fixed|regressed|holds", "evidence": str}], '
        '"lock_verdicts": [{"id": str, "verdict": "holds|violated", "evidence": str}]}.'
    )
    parts = [f"Independent zero-history {venue} reviewer (mode=`{mode}`).", _MODE_DIRECTIVES.get(mode, _MODE_DIRECTIVES["full"]), _ledger.FORMATIVE_REVIEW_CLAUSE, schema_hint]
    if focus:
        parts.append(f"FOCUS: {focus}")
    if ledger_ctx:
        parts.append(ledger_ctx)
    parts.append(f"--- MANUSCRIPT ---\n{manuscript}\n--- END MANUSCRIPT ---")
    return "\n\n".join(parts)
def run_review(
    target: Path, *, mode: str = "full", out_dir: Path | None = None, venue: str = "ICML", model: str = "",
    effort: str = "high", focus: str = "", single_file: bool = False, dry_run: bool = False, sync_ledger: bool = True,
    force_extra_round: bool = False, deadline_sec: int = 0, runner: Any = None,
    llm_caller: Callable[..., tuple[bool, dict[str, Any] | None, str, str, str]] | None = None,
) -> dict[str, Any]:
    eff_mode, info = (mode if mode in VALID_MODES else "full"), collect_manuscript(target, single_file=single_file)
    pdir = info["base_dir"]
    (dest := Path(out_dir).expanduser().resolve() if out_dir is not None else Path(tempfile.mkdtemp(prefix="rds_rev_out_"))).mkdir(parents=True, exist_ok=True)
    ev_sha256, budget = _paper_basis.resolve_canonical_evidence_sha256(pdir), _paper_basis.evaluate_review_error_budget(pdir)
    if not dry_run and not force_extra_round and budget["rounds_used"] >= budget["max_rounds"]:
        res = {
            "ok": False, "mode": eff_mode, "hard_stop": "REVIEW_ERROR_BUDGET_EXHAUSTED", "message": budget["message"],
            "manuscript_sha256": info["sha256"], "evidence_sha256": ev_sha256, "review_budget": budget,
        }
        _fs.atomic_write_json(dest / "review_summary.json", res)
        return res
    _, ledger_ctx = _ledger.load_ledger_prompt_context(pdir)
    prompt = _build_review_prompt(eff_mode, info["text"], venue=venue, focus=focus, ledger_ctx=ledger_ctx)
    if dry_run:
        res = {
            "ok": True, "dry_run": True, "mode": eff_mode, "manuscript_sha256": info["sha256"], "manuscript_sha": info["sha16"],
            "evidence_sha256": ev_sha256, "sources": info["sources"], "prompt_chars": len(prompt), "review_budget": budget,
        }
        _fs.atomic_write_json(dest / "review_summary.json", res)
        return res
    with isolated_temp_dir("rds_iso_rev_") as iso_dir:
        _fs.atomic_write_text(iso_dir / "manuscript.tex", info["text"])
        ok, parsed, raw, actual_mdl, diag = call_reviewer_json(
            prompt, cwd=iso_dir, model=model, effort=effort, out_file=dest / "review_raw.json",
            deadline_sec=deadline_sec, runner=runner, llm_caller=llm_caller,
        )
    if not ok or parsed is None:
        res = {
            "ok": False, "mode": eff_mode, "model": actual_mdl, "diagnostic": diag, "raw_excerpt": _clip(raw, 240),
            "manuscript_sha256": info["sha256"], "evidence_sha256": ev_sha256,
        }
        _fs.atomic_write_json(dest / "review_summary.json", res)
        return res
    verdict = str(parsed.get("verdict") or "").strip().lower()
    raw_blockers = parsed.get("blockers")
    schema_ok = verdict in _VALID_VERDICTS and isinstance(raw_blockers, list) and all(isinstance(b, dict) for b in raw_blockers)
    blockers = raw_blockers if isinstance(raw_blockers, list) else []
    major_blockers = [b for b in blockers if isinstance(b, dict) and str(b.get("severity") or "major").lower() in ("fatal", "critical", "major")]
    violated_locks = [v for v in (parsed.get("lock_verdicts") or []) if isinstance(v, dict) and str(v.get("verdict") or "").strip().lower() == "violated"]
    open_ledger = [v for v in (parsed.get("ledger_verdicts") or []) if isinstance(v, dict) and str(v.get("verdict") or "").strip().lower() in ("still_open", "regressed")]
    cm_rows = [c for c in (parsed.get("claim_evidence_matrix") or []) if isinstance(c, dict)]
    claim_audit = _ledger.reconcile_claims_with_ledger(pdir, claim_rows=cm_rows, main_text=info["text"]) if cm_rows else None
    ingested = _ledger.ingest_review_findings(pdir, major_blockers, manuscript_sha=info["sha16"]) if (sync_ledger and major_blockers) else []
    _paper_basis.record_critique_pass(pdir, mode=eff_mode, manuscript_sha=info["sha16"])
    claim_ok = True if claim_audit is None else bool(claim_audit.get("ok"))
    freeze_ok = verdict == "pass" and not major_blockers and not violated_locks and not open_ledger
    res = {
        "ok": bool(schema_ok and claim_ok and (freeze_ok if eff_mode == "freeze" else True)),
        "mode": eff_mode, "model": actual_mdl, "diagnostic": diag if schema_ok else "invalid_review_schema",
        "verdict": verdict or "invalid", "summary": str(parsed.get("summary") or ""), "blocking_count": len(major_blockers),
        "blockers": blockers, "violated_locks": violated_locks, "unresolved_ledger": open_ledger,
        "claim_audit": claim_audit, "ingested_issue_ids": ingested, "manuscript_sha256": info["sha256"],
        "manuscript_sha": info["sha16"], "evidence_sha256": ev_sha256, "sources": info["sources"],
    }
    _fs.atomic_write_json(dest / "review_summary.json", res)
    return res
def run_code_audit(
    code_paths: Sequence[Path], *, out_dir: Path, paper_target: Path | None = None, venue: str = "ICML",
    model: str = "", effort: str = "high", deadline_sec: int = 0, dry_run: bool = False, runner: Any = None,
    llm_caller: Callable[..., tuple[bool, dict[str, Any] | None, str, str, str]] | None = None,
) -> dict[str, Any]:
    (dest := Path(out_dir).expanduser().resolve()).mkdir(parents=True, exist_ok=True)
    git_rev = ""
    if code_paths and Path(code_paths[0]).exists():
        cp0 = Path(code_paths[0]).resolve()
        try:
            git_rev = subprocess.check_output(["git", "-C", str(cp0 if cp0.is_dir() else cp0.parent), "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.SubprocessError):
            git_rev = ""
    with isolated_temp_dir("rds_iso_code_") as iso_dir:
        manifest = prepare_code_bundle(code_paths, out_dir=iso_dir, paper_target=paper_target)
        if not dry_run and (manifest["missing_paths"] or manifest["file_count"] == 0 or manifest["skipped_too_big"]):
            res = {"mode": "code-audit", "ok": False, "clean": False, "error": "incomplete, empty, or missing code bundle", **manifest}
            _fs.atomic_write_json(dest / "code_audit_summary.json", res)
            return res
        prompt = (
            f"Audit staged code in `code/` for {venue} soundness defects, data leakage, and silent failures.\n"
            f"Files ({manifest['file_count']}): {', '.join(manifest['files'])}\n"
            'Return STRICT JSON: {"summary": str, "soundness_5": int, "issues": [{"id": str, "severity": "critical|major|minor", "where": str, "summary": str}]}.'
        )
        if dry_run:
            res = {"mode": "code-audit", "dry_run": True, "ok": False, "clean": False, "git_rev": git_rev, "prompt_chars": len(prompt), **manifest}
            _fs.atomic_write_json(dest / "code_audit_summary.json", res)
            return res
        ok, parsed, raw, actual_mdl, diag = call_reviewer_json(
            prompt, cwd=iso_dir, model=model, effort=effort, out_file=dest / "code_audit_raw.json",
            deadline_sec=deadline_sec, runner=runner, llm_caller=llm_caller,
        )
    if not ok or parsed is None:
        res = {"mode": "code-audit", "ok": False, "clean": False, "model": actual_mdl, "error": diag or _clip(raw, 240), "git_rev": git_rev, **manifest}
        _fs.atomic_write_json(dest / "code_audit_summary.json", res)
        return res
    raw_issues, score = parsed.get("issues"), parsed.get("soundness_5")
    score_ok = isinstance(score, (int, float)) and not isinstance(score, bool) and 1.0 <= float(score) <= 5.0
    schema_ok = isinstance(raw_issues, list) and all(isinstance(i, dict) for i in raw_issues) and score_ok
    issues = raw_issues if isinstance(raw_issues, list) else []
    blocking = [i for i in issues if isinstance(i, dict) and str(i.get("severity") or "major").lower() in ("fatal", "critical", "major")]
    res = {
        "mode": "code-audit", "ok": schema_ok, "clean": bool(schema_ok and not blocking), "model": actual_mdl, "git_rev": git_rev,
        "soundness_5": score, "summary": str(parsed.get("summary") or ""), "blocking_count": len(blocking), "issues": issues,
        **({} if schema_ok else {"error": "invalid_code_audit_schema"}), **manifest,
    }
    _fs.atomic_write_json(dest / "code_audit_summary.json", res)
    return res
def format_review_compact(payload: dict[str, Any], *, out_dir: Path | None = None) -> str:
    st = "PASS" if payload.get("ok") else "FAIL"
    lines = [f"REVIEW [{st}] mode={payload.get('mode', 'review')} blocking={payload.get('blocking_count', 0)} verdict={payload.get('verdict', '?')}"]
    if payload.get("summary"):
        lines.append(f"  summary: {_clip(payload['summary'], 160)}")
    lim = 6
    for it in (payload.get("blockers") or payload.get("issues") or [])[0:lim]:
        if isinstance(it, dict):
            lines.append(f"  [{it.get('severity', 'major')}] {it.get('location') or it.get('where') or '-'}: {_clip(it.get('issue') or it.get('summary'), 120)}")
    if out_dir is not None:
        lines.append(f"FULL_REPORT: {out_dir}")
    return "\n".join(lines) + "\n"
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds review", description="Single-agent zero-history manuscript and code reviewer.")
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--mode", choices=VALID_MODES, default="full")
    for flg, df in (("--venue", "ICML"), ("--model", ""), ("--effort", "high"), ("--focus", "")):
        ap.add_argument(flg, default=df)
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--code", action="append", type=Path, default=[])
    for flg in ("--with-paper", "--single-file", "--blank-bundle", "--no-ledger-sync", "--force-extra-round", "--require-clean", "--compact", "--dry-run"):
        ap.add_argument(flg, action="store_true")
    ap.add_argument("--deadline", type=int, default=0)
    args = ap.parse_args(argv)
    out_dir = args.out_dir or Path(tempfile.mkdtemp(prefix="rds_review_"))
    if args.blank_bundle:
        if args.target is None:
            ap.error("target is required with --blank-bundle")
        print(json.dumps(prepare_blank_bundle(args.target, out_dir=args.out_dir, single_file=args.single_file), ensure_ascii=False, indent=2))
        return 0
    _emit = lambda p: print(format_review_compact(p, out_dir=out_dir) if args.compact else json.dumps(p, ensure_ascii=False, indent=2), end="" if args.compact else "\n")
    if args.mode == "code-audit":
        paths = list(args.code) + ([args.target] if (not args.with_paper and args.target is not None) else [])
        res = run_code_audit(
            paths, out_dir=out_dir, paper_target=(args.target if (args.with_paper and args.target) else None),
            venue=args.venue, model=args.model, effort=args.effort, deadline_sec=args.deadline, dry_run=args.dry_run,
        )
        _emit(res)
        return 0 if args.dry_run else (0 if (res.get("clean") if args.require_clean else res.get("ok")) else 1)
    if args.target is None:
        ap.error("target manuscript is required")
    res = run_review(
        args.target, mode=args.mode, out_dir=out_dir, venue=args.venue, model=args.model, effort=args.effort,
        focus=args.focus, single_file=args.single_file, dry_run=args.dry_run, sync_ledger=not args.no_ledger_sync,
        force_extra_round=args.force_extra_round, deadline_sec=args.deadline,
    )
    _emit(res)
    return 0 if args.dry_run else (0 if res.get("ok") else 1)
