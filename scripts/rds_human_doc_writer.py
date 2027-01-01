"""Route-B Clean-Room Writer, Two-Pass Rewriter & CLI Entrypoint for `rds doc` (`rds_human_doc_writer.py`)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import rds_causal_prefix as _rcp  # noqa: E402
import rds_human_doc as _rhd  # noqa: E402
import rds_profile  # noqa: E402

_LOCKED_MARKER_RE = re.compile(r"(?m)^---\s*(?:END\s+)?LOCKED\s+VERIFIED\s+PREFIX[^\n]*---\s*$")


def _atomic_write_safe(dest: Path, text: str, *, expected_prev_sha256: str = "") -> None:
    """Reject symlinks/reparse points, verify optional `expected_prev_sha256` against live disk, and `os.replace`."""
    _rhd.assert_no_symlink_or_reparse(dest, check_leaf=os.path.lexists(str(dest)))
    out_p = dest.expanduser().resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    if expected_prev_sha256:
        cur_sha = hashlib.sha256(out_p.read_bytes()).hexdigest() if out_p.is_file() else ""
        if cur_sha != expected_prev_sha256:
            raise RuntimeError("CONCURRENT_SOURCE_MODIFIED: target file changed on disk during clean-room rewrite")
    fd, tmp_s = tempfile.mkstemp(prefix=f".{out_p.name}.", suffix=".tmp", dir=str(out_p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        if expected_prev_sha256:
            cur_sha2 = hashlib.sha256(out_p.read_bytes()).hexdigest() if out_p.is_file() else ""
            if cur_sha2 != expected_prev_sha256:
                raise RuntimeError("CONCURRENT_SOURCE_MODIFIED: target file changed on disk before commit")
        os.replace(tmp_s, str(out_p))
    except Exception:
        Path(tmp_s).unlink(missing_ok=True)
        raise


def _stitch_locked_prefix(locked_prefix: str, raw_suffix: str) -> tuple[bool, str]:
    """Safely join `locked_prefix` with regenerated suffix, stripping exact echoed prefixes and rejecting marker leaks."""
    clean_suf = _rhd.unwrap_outer_markdown_fence(raw_suffix or "").strip()
    clean_suf = _LOCKED_MARKER_RE.sub("", clean_suf).strip()
    if not locked_prefix.strip():
        return bool(clean_suf), (clean_suf + "\n" if clean_suf else "")
    lp = locked_prefix.strip()
    if clean_suf.startswith(lp):
        clean_suf = clean_suf[len(lp) :].lstrip()
    else:
        lp_first_line = lp.splitlines()[0].strip()
        if lp_first_line.startswith("# ") and clean_suf.startswith(lp_first_line):
            after_h1 = clean_suf[len(lp_first_line) :].lstrip()
            if lp[len(lp_first_line) :].strip() and after_h1.startswith(lp[len(lp_first_line) :].strip()):
                clean_suf = after_h1[len(lp[len(lp_first_line) :].strip()) :].lstrip()
            else:
                return False, ""
    if not clean_suf:
        return False, ""
    return True, f"{lp}\n\n{clean_suf}\n"


def _total_audit_faults(aud: dict[str, Any]) -> int:
    return (
        int(aud["sequential_dag"]["fault_count"])
        + int(aud["ai_smell"]["finding_count"])
        + int(aud["archive_readability"]["finding_count"])
        + int((aud.get("blind_cloze") or {}).get("stall_count") or 0)
    )


def select_cleanroom_model(genre: str, *, tier: str = "auto", explicit_model: str = "") -> str:
    if explicit_model.strip():
        return explicit_model.strip()
    eff_tier = (tier or "auto").strip().lower()
    if eff_tier == "frontier" or (eff_tier == "auto" and genre in _rhd.FRONTIER_DEFAULT_GENRES):
        return rds_profile.role_model("cross-family-reviewer", skill="paper-write") or "gpt-6.3-astra"
    return rds_profile.role_model("pi-worker", skill="paper-write") or "stepthesis/step-5"


def compile_fact_sheet_from_source(
    target: Path | None = None,
    *,
    genre: str = "auto",
    title: str = "",
    glossary: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Extract a sanitized `TopologicalFactSheet` from an existing `.md`/`.tex` file or RDS project directory."""
    if target is not None:
        _rhd.assert_no_symlink_or_reparse(target)
    ws = _rhd.rds_workspace.discover_workspace(target)
    proj_root = Path(ws["project_root"]).resolve()
    eff_target = target.expanduser().resolve() if target is not None else proj_root

    if eff_target.is_file():
        raw = _rhd.sanitize_text_for_cleanroom(
            eff_target.read_text(encoding="utf-8-sig", errors="replace"),
            project_root=proj_root,
            glossary=glossary,
        )
        eff_genre = _rhd.infer_genre(raw, name=eff_target.name, explicit=genre)
        slices = _rcp.build_causal_prefix_slices(raw, mode="all_sections")
        units: list[dict[str, Any]] = []
        seen_vars: set[str] = set()
        for idx, sl in enumerate(slices, 1):
            span = sl["focus_span"].strip()
            lines = [ln.strip() for ln in span.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            heading = sl["title"].split(": ", 1)[-1].split(" (0 bytes", 1)[0][:90]
            anchor = lines[0][:220] if lines else heading
            local_defs = sorted(_rcp._extract_vars_outside_spans(span, []))
            no_curr = _rcp._mask_currency_dollars(span)
            used_vars = sorted({m.group(1) for im in _rhd._INLINE_MATH_RE.finditer(no_curr) for m in re.finditer(r"\b([a-zA-Z])\b", im.group(0))})
            reqs = [f"var:{v}" for v in used_vars if f"var:{v}" in seen_vars and v not in local_defs]
            provs = [f"sec_{idx}", *[f"var:{v}" for v in local_defs]]
            seen_vars.update(f"var:{v}" for v in local_defs)
            units.append({
                "id": f"U{idx}", "heading": heading,
                "role": "problem" if idx == 1 else ("boundary" if idx == len(slices) else "mechanism"),
                "requires": reqs, "provides": provs, "concrete_anchor": anchor, "facts": lines[:60],
            })
        if not units:
            first_ln = next((ln.strip() for ln in raw.splitlines() if ln.strip()), eff_target.stem)
            units = [{
                "id": "U1", "heading": title or eff_target.stem, "role": "problem",
                "requires": [], "provides": ["opening"], "concrete_anchor": first_ln[:220],
                "facts": [ln.strip() for ln in raw.splitlines() if ln.strip()][:60],
            }]
        return {
            "schema": "rds.human_doc_factsheet.v1", "genre": eff_genre, "title": title or eff_target.stem,
            "reader_baseline": ["domain basics"], "term_glossary": dict(glossary or {}), "units": units,
        }

    eff_genre = genre if (genre in _rhd.VALID_GENRES and genre != "auto") else "handoff"
    goal_p = eff_target / "GOAL.md"
    goal_lines = [
        ln.strip().lstrip("#-* ").strip()
        for ln in (goal_p.read_text(encoding="utf-8-sig", errors="replace").splitlines() if goal_p.is_file() else [])
        if ln.strip()
    ]
    prog = _rhd.rds_fs_util.read_json_safe(eff_target / "program.json") or {}
    confirmed = [
        _rhd.sanitize_text_for_cleanroom(str(p.get("title") or p.get("id") or ""), project_root=proj_root, glossary=glossary)
        for p in (prog.get("propositions") or [])
        if isinstance(p, dict) and str(p.get("status") or "").lower() in ("confirmed", "proved")
    ]
    falsified = [
        _rhd.sanitize_text_for_cleanroom(str(p.get("title") or p.get("id") or ""), project_root=proj_root, glossary=glossary)
        for p in (prog.get("propositions") or [])
        if isinstance(p, dict) and str(p.get("status") or "").lower() in ("falsified", "refuted")
    ]
    anchor0 = _rhd.sanitize_text_for_cleanroom(
        goal_lines[0] if goal_lines else f"{eff_target.name} core problem and verified status",
        project_root=proj_root,
        glossary=glossary,
    )
    goal_facts = [_rhd.sanitize_text_for_cleanroom(x, project_root=proj_root, glossary=glossary) for x in (goal_lines[:6] or [anchor0])]
    units = [
        {
            "id": "U1", "heading": "Problem & Core Verdict", "role": "problem",
            "requires": [], "provides": ["core_problem", "headline_verdict"],
            "concrete_anchor": anchor0, "facts": goal_facts,
        },
        {
            "id": "U2", "heading": "Verified Mechanisms & Evidence", "role": "evidence",
            "requires": ["core_problem"], "provides": ["verified_mechanisms"],
            "concrete_anchor": confirmed[0] if confirmed else "Primary verified baseline comparison",
            "facts": confirmed[:15] or ["No confirmed propositions recorded yet."],
        },
        {
            "id": "U3", "heading": "Boundaries, Dead Ends & Next Check", "role": "boundary",
            "requires": ["verified_mechanisms"], "provides": ["scope_boundaries"],
            "concrete_anchor": falsified[0] if falsified else "Explicit validity boundary and next falsification test",
            "facts": falsified[:15] or ["Document explicit failure regime before expanding scope."],
        },
    ]
    return {
        "schema": "rds.human_doc_factsheet.v1", "genre": eff_genre, "title": title or eff_target.name,
        "reader_baseline": [], "term_glossary": dict(glossary or {}), "units": units,
    }


def build_cleanroom_writer_prompt(
    sheet: dict[str, Any],
    *,
    preserved_prefix: str = "",
    start_unit_idx: int = 0,
    repair_note: str = "",
) -> str:
    """Build zero-insider Route-B prompt exposing ONLY the sanitized `TopologicalFactSheet` and Genre Funnel."""
    genre = _rhd.infer_genre(explicit=str(sheet.get("genre") or "general"))
    funnel = _rhd.GENRE_FUNNELS.get(genre, _rhd.GENRE_FUNNELS["general"])
    seq_lines = "\n".join(f"  {ln}" for ln in funnel["sequence"])
    prefix_blk = (
        f"\n--- LOCKED VERIFIED PREFIX (READ-ONLY CONTEXT; OUTPUT ONLY THE CONTINUATION STARTING AT UNIT #{start_unit_idx + 1}, DO NOT REPEAT THIS PREFIX) ---\n"
        f"{preserved_prefix.strip()}\n--- END LOCKED VERIFIED PREFIX ---\n"
        if preserved_prefix.strip()
        else ""
    )
    rep_blk = f"\nUPSTREAM REPAIR REQUIREMENT: {repair_note}\n" if repair_note else ""
    return (
        "You are a clean-room human technical author writing strictly from the sanitized Topological Fact-Sheet file.\n"
        "CRITICAL SEQUENTIAL READABILITY & ZERO-AI-SMELL RULES:\n"
        "1. Front-to-Back Prerequisite Rule: every sentence may ONLY rely on `reader_baseline` or concepts already introduced "
        "in earlier paragraphs (`Prereq(s_{t+1}) <= Known_t`). Never mention later sections' definitions or unglossed shorthands.\n"
        "2. Concrete-First & Ordinary Action Verbs: open directly from the concrete problem, test, counterexample, or verdict. "
        "Use direct action verbs (`做/试/查/改/验证` or `test/measure/bound/replace`); ban era clichés (`随着…飞速发展` / `In recent years`), "
        "meta-announcements (`下面我们将讨论`), bureaucratic packaging (`构建反馈闭环/经验沉淀/全方位赋能/delve into tapestry`), "
        "staged triple contrasts (`不是A，也不是B，而是C`), perception filler (`我逐渐意识到`), and hollow endings (`未来可期` / `paving the way`).\n"
        "3. Fact & Formula Conservation: preserve EVERY numeric value, percentage, math expression, link, negation, and uncertainty qualifier "
        "from the Fact-Sheet verbatim. Never invent facts, anecdotes, or unverified claims.\n"
        "4. Anti-Compression-Bomb: write clear prose transitions and compact `<=5`-row tables; NEVER stuff 3+ defensive parentheticals into one paragraph.\n"
        f"Target Genre: `{genre}` — {funnel['label']}\n{seq_lines}\nAvoid: {funnel['anti_patterns']}\n"
        f"{rep_blk}{prefix_blk}"
        "Output ONLY the raw Markdown/LaTeX text (do NOT wrap the whole output in outer ```markdown fences; zero chat preambles).\n"
    )


def _default_cleanroom_dispatch(prompt: str, context_name: str, context_body: str, model: str, timeout: int = 240) -> tuple[bool, str]:
    import dispatch_gpt

    with rds_profile.isolated_temp_dir("rds_cleanroom_doc_") as iso_dir:
        (iso_dir / context_name).write_text(context_body, encoding="utf-8")
        res = dispatch_gpt.dispatch_worker(
            repo=iso_dir,
            task_id="cleanroom-doc",
            prompt=prompt,
            model=model,
            sandbox="read-only",
            pure_reasoning=True,
            strict_context=True,
            context_files=[context_name],
            per_file_cap=75_000,
            total_cap=75_000,
            timeout=timeout,
        )
    txt = str(res.get("reply") or res.get("stdout") or "").strip()
    return bool(res.get("ok") and txt), txt


def run_cleanroom_write(
    sheet: dict[str, Any],
    *,
    out_path: Path | None = None,
    tier: str = "auto",
    model: str = "",
    blind_cloze: bool = False,
    dry_run: bool = False,
    writer_fn: Callable[[str, str, str, str], tuple[bool, str]] | None = None,
    cloze_runner: Any = None,
) -> dict[str, Any]:
    """Execute Route-B Clean-Room generation: DAG check -> allowlisted sheet -> isolated writer -> audit -> 1 upstream repair."""
    dag_chk = _rhd.validate_fact_sheet_dag(sheet)
    if not dag_chk["ok"]:
        return {"ok": False, "stage": "fact_sheet_dag", "errors": dag_chk["errors"], "fact_sheet_dag": dag_chk}
    if out_path is not None:
        _rhd.assert_no_symlink_or_reparse(out_path, check_leaf=os.path.lexists(str(out_path)))

    clean_sheet = _rhd.canonicalize_fact_sheet(sheet)
    genre = clean_sheet["genre"]
    eff_model = select_cleanroom_model(genre, tier=tier, explicit_model=model)
    prompt = build_cleanroom_writer_prompt(clean_sheet)
    sheet_json = json.dumps(clean_sheet, ensure_ascii=False, indent=2) + "\n"
    if dry_run:
        return {"ok": True, "dry_run": True, "genre": genre, "model": eff_model, "fact_sheet_dag": dag_chk, "prompt_chars": len(prompt)}

    wfn = writer_fn or (lambda pr, cn, cb, mdl: _default_cleanroom_dispatch(pr, cn, cb, mdl))
    w_ok, raw_draft = wfn(prompt, "factsheet.json", sheet_json, eff_model)
    draft = _rhd.unwrap_outer_markdown_fence(raw_draft)
    if not w_ok or not draft.strip():
        return {"ok": False, "stage": "cleanroom_writer", "model": eff_model, "errors": ["CLEANROOM_WRITER_FAILED"]}

    doc_name = out_path.name if out_path is not None else ("section.tex" if genre == "paper_section" else "doc.md")
    aud1 = _rhd.audit_human_document(draft, name=doc_name, genre=genre, blind_cloze=blind_cloze, model=eff_model, runner=cloze_runner)
    par1 = _rhd.verify_fact_parity(clean_sheet, draft)
    repaired = False

    if not (aud1["ok"] and par1["ok"]):
        rep = aud1["upstream_repair"]
        k_idx = max(0, int(rep["earliest_break_section"]) - 1) if rep else 0
        slices = _rcp.build_causal_prefix_slices(draft, mode="all_sections")
        locked_prefix = slices[k_idx - 1]["visible_prefix"] if (k_idx > 0 and slices and k_idx < len(slices)) else ""
        why_note = "; ".join((rep["issues_at_break"] if rep else []) + par1["errors"])[:420]
        rep_prompt = build_cleanroom_writer_prompt(clean_sheet, preserved_prefix=locked_prefix, start_unit_idx=k_idx, repair_note=why_note)
        w2_ok, raw_draft2 = wfn(rep_prompt, "factsheet.json", sheet_json, eff_model)
        if w2_ok and raw_draft2.strip():
            s_ok, merged = _stitch_locked_prefix(locked_prefix, raw_draft2)
            if s_ok:
                aud2 = _rhd.audit_human_document(merged, name=doc_name, genre=genre, blind_cloze=blind_cloze, model=eff_model, runner=cloze_runner)
                par2 = _rhd.verify_fact_parity(clean_sheet, merged)
                if par2["ok"] and (aud2["ok"] or _total_audit_faults(aud2) < _total_audit_faults(aud1)):
                    draft, aud1, par1, repaired = merged, aud2, par2, True

    leaked_ph = _rhd._PLACEHOLDER_TOKEN_RE.findall(draft)
    extra_errs = [f"PLACEHOLDER_LEAK_IN_OUTPUT: {', '.join(sorted(set(leaked_ph)))}"] if leaked_ph else []
    final_ok = bool(aud1["ok"] and par1["ok"] and not extra_errs)
    final_txt = draft.rstrip() + "\n"
    if final_ok and out_path is not None:
        _atomic_write_safe(out_path, final_txt)
    return {
        "ok": final_ok, "genre": genre, "model": eff_model, "repaired_upstream": repaired,
        "out_path": str(out_path.expanduser().resolve()) if (final_ok and out_path is not None) else None,
        "text": final_txt, "audit": aud1, "fact_parity": par1,
        "errors": par1["errors"] + extra_errs + ([] if aud1["ok"] else ["SEQUENTIAL_OR_AI_SMELL_GATE_FAILED"]),
    }


def run_cleanroom_rewrite(
    target: Path,
    *,
    out_path: Path | None = None,
    in_place: bool = False,
    genre: str = "auto",
    tier: str = "auto",
    model: str = "",
    blind_cloze: bool = False,
    allow_sentence_delete: bool = False,
    dry_run: bool = False,
    writer_fn: Callable[[str, str, str, str], tuple[bool, str]] | None = None,
    cloze_runner: Any = None,
) -> dict[str, Any]:
    """Two-pass clean-room naturalization with reversible placeholder vault, atomic write, and comprehension lock."""
    _rhd.assert_no_symlink_or_reparse(target)
    if out_path is not None:
        _rhd.assert_no_symlink_or_reparse(out_path, check_leaf=os.path.lexists(str(out_path)))
    p = Path(target).expanduser().resolve()
    orig_bytes = p.read_bytes()
    pre_sha = hashlib.sha256(orig_bytes).hexdigest()
    orig = orig_bytes.decode("utf-8-sig", errors="replace")
    eff_genre = _rhd.infer_genre(orig, name=p.name, explicit=genre)
    eff_model = select_cleanroom_model(eff_genre, tier=tier, explicit_model=model)
    before_aud = _rhd.audit_human_document(orig, name=p.name, genre=eff_genre, blind_cloze=blind_cloze, model=eff_model, runner=cloze_runner)
    if dry_run:
        return {"ok": True, "dry_run": True, "genre": eff_genre, "model": eff_model, "before_audit": before_aud}

    ws = _rhd.rds_workspace.discover_workspace(p)
    proj_root = Path(ws["project_root"]).resolve()
    fm_prefix = ""
    raw_lines = orig.splitlines()
    if raw_lines and raw_lines[0].strip() == "---":
        for j in range(1, min(len(raw_lines), 45)):
            if raw_lines[j].strip() in ("---", "..."):
                fm_prefix = "\n".join(raw_lines[: j + 1]) + "\n\n"
                break
    sanitized_src, vault = _rhd.sanitize_with_vault(orig, project_root=proj_root)
    funnel = _rhd.GENRE_FUNNELS.get(eff_genre, _rhd.GENRE_FUNNELS["general"])
    issues_hint = json.dumps(before_aud["upstream_repair"] or {}, ensure_ascii=False)
    ph_note = " Preserve any `<HOST_PATH_k>` / `<REDACTED_SECRET_k>` tokens verbatim." if vault else ""
    prompt = (
        "Perform a TWO-PASS clean-room rewrite of the attached document for a first-time sequential human reader:\n"
        "Pass 1: Restore top-to-bottom prerequisite order (`Prereq(s_{t+1}) <= Known_t`) from the earliest break, "
        "remove chat/tool residue, throat-clearing, bureaucratic packaging (`构建闭环/经验沉淀/赋能`), staged `不是A而是B` "
        "contrasts, hollow endings (`未来可期`), and unpack parenthetical disclaimer bombs.\n"
        "Pass 2: Cold-read continuously to remove uniform robotic sentence lengths, synonym churn, or lost concrete anchors, "
        f"while preserving 100% of numbers, formulas, links/wikilinks, citations, negations, and epistemic uncertainty qualifiers.{ph_note}\n"
        f"Target Genre: `{eff_genre}` ({funnel['label']}). Diagnosed upstream break: {issues_hint}\n"
        "Return ONLY the raw revised document text (do NOT wrap in outer ```markdown fences).\n"
    )
    wfn = writer_fn or (lambda pr, cn, cb, mdl: _default_cleanroom_dispatch(pr, cn, cb, mdl))
    w_ok, raw_cand = wfn(prompt, p.name, sanitized_src, eff_model)
    cand_sanitized = _rhd.unwrap_outer_markdown_fence(raw_cand)
    if not w_ok or not cand_sanitized.strip():
        return {"ok": False, "errors": ["CLEANROOM_REWRITE_FAILED"], "before_audit": before_aud}

    vault_ok, cand_restored, missing_ph = _rhd.restore_from_vault(cand_sanitized, vault)
    if fm_prefix and not cand_restored.lstrip().startswith("---"):
        cand_restored = fm_prefix + cand_restored.lstrip()
    after_aud = _rhd.audit_human_document(cand_restored, name=p.name, genre=eff_genre, blind_cloze=blind_cloze, model=eff_model, runner=cloze_runner)
    parity = _rhd.verify_fact_parity(orig, cand_restored, allow_sentence_delete=allow_sentence_delete)

    before_seq_faults = before_aud["sequential_dag"]["fault_count"] + int((before_aud.get("blind_cloze") or {}).get("stall_count") or 0)
    after_seq_faults = after_aud["sequential_dag"]["fault_count"] + int((after_aud.get("blind_cloze") or {}).get("stall_count") or 0)
    errors = list(parity["errors"])
    if not vault_ok:
        errors.append(f"PROTECTED_SPAN_PLACEHOLDER_LOST: {', '.join(missing_ph)}")
    if after_seq_faults > before_seq_faults:
        errors.append(f"COMPREHENSION_REGRESSION_REJECTED: sequential faults/stalls worsened ({before_seq_faults} -> {after_seq_faults})")
    if not after_aud["ok"]:
        errors.append("POST_REWRITE_HUMAN_READABILITY_UNMET")

    accepted = len(errors) == 0
    raw_dest = target if in_place else out_path
    final_txt = cand_restored.rstrip() + "\n"
    if accepted and raw_dest is not None:
        _atomic_write_safe(raw_dest, final_txt, expected_prev_sha256=(pre_sha if in_place else ""))
    return {
        "ok": accepted, "accepted": accepted, "genre": eff_genre, "model": eff_model,
        "out_path": str(raw_dest.expanduser().resolve()) if (accepted and raw_dest is not None) else None,
        "before_audit": before_aud, "after_audit": after_aud, "fact_parity": parity,
        "errors": errors, "text": final_txt,
    }


def format_audit_report(res: dict[str, Any]) -> str:
    if res.get("schema") == "rds.human_doc_dir_audit.v1":
        st = "PASS" if res["ok"] else "FAIL"
        lines = [f"HUMAN DOC AUDIT [{st}] checked={res['files_checked']} failed={res['failed_count']} path={res['path']}"]
        for row in res["files"]:
            if not row["ok"]:
                rep = row["upstream_repair"] or {}
                lines.append(
                    f"  - FAIL {row['file']} (dag={row['dag_faults']}, smell={row['ai_smell_findings']}, "
                    f"archive={row['archive_findings']}) -> break@{rep.get('earliest_break_title', '?')}"
                )
        return "\n".join(lines)

    st = "PASS" if res["ok"] else "FAIL"
    lines = [f"HUMAN DOC AUDIT [{st}] target={res['name']} format={res['doc_format']} genre={res['genre']}"]
    for f in res["sequential_dag"]["faults"]:
        lines.append(f"  - [SEQ][{f['code']}] {f['section']}: {f['detail']}")
    for f in res["ai_smell"]["findings"]:
        lines.append(f"  - [SMELL][{f['code']}] L{f['line']}: `{f['snippet']}` -> {f['prescription']}")
    for f in res["archive_readability"]["findings"]:
        lines.append(f"  - [ARCH][{f['code']}] L{f['line']}: {f['prefer']}")
    if rep := res.get("upstream_repair"):
        lines.append(f"  UPSTREAM REPAIR: {rep['instruction']}")
    return "\n".join(lines)


def _discover_dirty_human_docs(scan_dir: Path) -> list[Path]:
    import subprocess

    try:
        proc = subprocess.run(
            ["git", "-C", str(scan_dir), "status", "--porcelain", "-z", "-uall"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False,
        )
        if proc.returncode != 0:
            return []
        git_top_proc = subprocess.run(
            ["git", "-C", str(scan_dir), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if git_top_proc.returncode != 0 or not (git_top_proc.stdout or "").strip():
        return []
    git_top = Path((git_top_proc.stdout or "").strip()).resolve()
    scan_res = scan_dir.resolve()
    found: list[Path] = []
    seen: set[Path] = set()
    entries = (proc.stdout or "").split("\0")
    i = 0
    while i < len(entries):
        ent = entries[i]
        if len(ent) >= 4:
            code, rel = ent[:2], ent[3:].replace("\\", "/")
            if ("R" in code or "C" in code) and i + 1 < len(entries) and entries[i + 1]:
                i += 1
            cand = git_top / rel
            try:
                if os.path.lexists(str(cand)) and not cand.is_symlink():
                    st = os.lstat(cand)
                    if not _rhd.rds_fs_util.stat_is_reparse_or_link(st, str(cand)):
                        c_res = cand.resolve()
                        if c_res.is_file() and c_res.is_relative_to(scan_res):
                            rel_to_scan = c_res.relative_to(scan_res).as_posix()
                            if _rhd.is_auditable_human_relpath(rel_to_scan, include_tex=False) and c_res not in seen:
                                seen.add(c_res)
                                found.append(c_res)
            except OSError:
                pass
        i += 1
    return sorted(found)


def integrate_verify_human_doc(
    target: Path | None,
    checks_run: list[str],
    check_statuses: dict[str, str],
    errors: list[str],
    warnings: list[str],
    *,
    root: Path | None = None,
) -> None:
    """Automatic `rds verify` gate for explicit `.md`/`.tex` targets AND newly written/dirty human `.md` deliverables."""
    cands: list[tuple[str, Path]] = []
    if target is not None and target.is_file() and target.suffix.lower() in (".md", ".markdown", ".tex"):
        cands = [(target.name, target)]
    else:
        scan_dir = target if (target is not None and target.is_dir()) else root
        if scan_dir is not None and scan_dir.is_dir():
            for p in _discover_dirty_human_docs(scan_dir):
                cands.append((p.relative_to(scan_dir.resolve()).as_posix(), p))
    if not cands:
        return
    checks_run.append("human_doc")
    all_ok = True
    for label, p in cands:
        res = _rhd.audit_human_document(p, name=label)
        if not res["ok"]:
            all_ok = False
        pfx = f"human_doc[{label}]" if len(cands) > 1 or (target is None or target.is_dir()) else "human_doc"
        for f in res["sequential_dag"]["faults"]:
            errors.append(f"{pfx}[{f['code']}]: {f['detail']}")
        for f in res["ai_smell"]["findings"]:
            errors.append(f"{pfx}[{f['code']}] L{f['line']}: {f['snippet']}")
        for f in res["archive_readability"]["findings"]:
            errors.append(f"{pfx}[{f['code']}] L{f['line']}: {f['prefer']}")
    check_statuses["human_doc"] = "PASS" if all_ok else "FAIL"


def check_handoff_human_readability(current: Any) -> tuple[bool, str, str]:
    """Audit Markdown handoff payloads for sequential readability and zero AI smell."""
    if not (isinstance(current, Path) or (isinstance(current, str) and not current.lstrip().startswith("{"))):
        return True, "", ""
    raw_md = current.read_text(encoding="utf-8-sig", errors="replace") if isinstance(current, Path) else current
    h_name = current.name if isinstance(current, Path) else "handoff.md"
    doc_aud = _rhd.audit_human_document(raw_md, name=h_name, genre="handoff")
    if doc_aud["ok"]:
        return True, h_name, ""
    codes = [
        *(f["code"] for f in doc_aud["sequential_dag"]["faults"]),
        *(f["code"] for f in doc_aud["ai_smell"]["findings"]),
        *(f["code"] for f in doc_aud["archive_readability"]["findings"]),
    ]
    return False, h_name, f"handoff failed sequential/zero-AI-smell audit ({', '.join(codes[:4])}); rewrite cleanly via `rds doc rewrite`"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="rds doc",
        description="Universal Route-B Clean-Room Human Document Pipeline & Sequential Readability Gate.",
    )
    sub = ap.add_subparsers(dest="subcmd")

    p_aud = sub.add_parser("audit", help="Audit `.md` / `.tex` file or directory for sequential readability & zero AI smell")
    p_aud.add_argument("target", nargs="?", type=Path, default=Path("."))
    p_aud.add_argument("--genre", choices=_rhd.VALID_GENRES, default="auto")
    p_aud.add_argument("--include-state-docs", action="store_true", help="Also audit internal STATUS.md / NOTEBOOK.md")
    p_aud.add_argument("--blind-cloze", action="store_true", help="Run physical byte-truncated prefix Cloze reader")
    p_aud.add_argument("--model", default="")
    p_aud.add_argument("--json", action="store_true")

    p_pln = sub.add_parser("plan", help="Compile or validate/toposort a sanitized TopologicalFactSheet JSON")
    p_pln.add_argument("target", nargs="?", type=Path, default=None)
    p_pln.add_argument("--genre", choices=_rhd.VALID_GENRES, default="auto")
    p_pln.add_argument("--title", default="")
    p_pln.add_argument("--toposort", action="store_true")
    p_pln.add_argument("--out", type=Path, default=None)
    p_pln.add_argument("--json", action="store_true")

    p_wrt = sub.add_parser("write", help="Route-B clean-room document generation from TopologicalFactSheet")
    p_wrt.add_argument("--facts", type=Path, required=True, help="Path to TopologicalFactSheet JSON")
    p_wrt.add_argument("--out", type=Path, default=None)
    p_wrt.add_argument("--tier", choices=("auto", "worker", "frontier"), default="auto")
    p_wrt.add_argument("--model", default="")
    p_wrt.add_argument("--blind-cloze", action="store_true")
    p_wrt.add_argument("--dry-run", action="store_true")
    p_wrt.add_argument("--json", action="store_true")

    p_rew = sub.add_parser("rewrite", help="Route-B two-pass clean-room rewrite with fact-parity & comprehension lock")
    p_rew.add_argument("target", type=Path)
    p_rew.add_argument("--out", type=Path, default=None)
    p_rew.add_argument("--in-place", action="store_true")
    p_rew.add_argument("--genre", choices=_rhd.VALID_GENRES, default="auto")
    p_rew.add_argument("--tier", choices=("auto", "worker", "frontier"), default="auto")
    p_rew.add_argument("--model", default="")
    p_rew.add_argument("--blind-cloze", action="store_true")
    p_rew.add_argument("--allow-delete", action="store_true")
    p_rew.add_argument("--dry-run", action="store_true")
    p_rew.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if not args.subcmd:
        ap.print_help()
        return 0

    if args.subcmd == "audit":
        res = _rhd.audit_human_doc_path(
            args.target, genre=args.genre, include_state_docs=args.include_state_docs,
            blind_cloze=args.blind_cloze, model=args.model,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else format_audit_report(res))
        return 0 if res["ok"] else 1

    if args.subcmd == "plan":
        if args.target is not None and args.target.is_file() and args.target.suffix.lower() == ".json":
            _rhd.assert_no_symlink_or_reparse(args.target)
            sheet = json.loads(args.target.read_text(encoding="utf-8-sig"))
        else:
            sheet = _rhd.compile_fact_sheet_from_source(args.target, genre=args.genre, title=args.title)
        if args.toposort:
            sheet = _rhd.toposort_fact_sheet(sheet)
        chk = _rhd.validate_fact_sheet_dag(sheet)
        if args.out is not None and chk["ok"]:
            _atomic_write_safe(args.out, json.dumps(_rhd.canonicalize_fact_sheet(sheet), ensure_ascii=False, indent=2) + "\n")
        out_obj = {"ok": chk["ok"], "dag": chk, "fact_sheet": sheet}
        print(json.dumps(out_obj if args.json else sheet, ensure_ascii=False, indent=2))
        return 0 if chk["ok"] else 1

    if args.subcmd == "write":
        _rhd.assert_no_symlink_or_reparse(args.facts)
        sheet = json.loads(args.facts.expanduser().resolve().read_text(encoding="utf-8-sig"))
        res = run_cleanroom_write(
            sheet, out_path=args.out, tier=args.tier, model=args.model,
            blind_cloze=args.blind_cloze, dry_run=args.dry_run,
        )
        show_json = bool(args.json or args.dry_run or not res["ok"])
        print(json.dumps(res, ensure_ascii=False, indent=2) if show_json else res["text"], end="\n" if show_json else "")
        return 0 if res["ok"] else 1

    res = run_cleanroom_rewrite(
        args.target, out_path=args.out, in_place=args.in_place, genre=args.genre,
        tier=args.tier, model=args.model, blind_cloze=args.blind_cloze,
        allow_sentence_delete=args.allow_delete, dry_run=args.dry_run,
    )
    show_json = bool(args.json or args.dry_run or not res["ok"])
    print(json.dumps(res, ensure_ascii=False, indent=2) if show_json else res["text"], end="\n" if show_json else "")
    return 0 if res["ok"] else 1
