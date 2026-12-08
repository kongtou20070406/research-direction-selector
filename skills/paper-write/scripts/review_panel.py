"""Unified blind conference review engine: Gate 1 Pitch, Gate 2/3 Review, Freeze & Randomized AB Compare."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (str(HERE), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import latex_text  # noqa: E402
import rds_profile  # noqa: E402
import rds_taste  # noqa: E402

_TEX_INPUT_RE = re.compile(r"\\(?:input|include)\{([^}]+)\}")
_WORD_RE = re.compile(r"[a-zA-Z0-9_]{3,}|[\u4e00-\u9fff]{2,}")
_STOP = frozenset({"the", "and", "for", "with", "that", "this", "from", "are", "was", "have", "not", "paper", "section"})
_SEV_RANK = {"fatal": 0, "major": 1, "minor": 2}
_KIND_RANK = {"evidence": 0, "presentation": 1}


def strip_tex_comments(text: str) -> str:
    return latex_text.strip_tex_comments(text)


def _expand_tex_inputs(text: str, *, base_dirs: list[Path], seen: set[Path], strip_comments: bool = True) -> str:
    work = strip_tex_comments(text) if strip_comments else text

    def _repl(m: re.Match[str]) -> str:
        raw = m.group(1).strip()
        for bdir in base_dirs:
            for cand in (bdir / raw, bdir / f"{raw}.tex"):
                if cand.is_file():
                    rc = cand.resolve()
                    if rc in seen:
                        return ""
                    seen.add(rc)
                    return _expand_tex_inputs(rc.read_text(encoding="utf-8-sig", errors="replace"), base_dirs=base_dirs, seen=seen, strip_comments=strip_comments)
        return m.group(0)

    out = _TEX_INPUT_RE.sub(_repl, work)
    return re.sub(r"\n{3,}", "\n\n", out).strip() + "\n" if strip_comments else out


def _extract_pdf_text(pdf_path: Path) -> str:
    try:
        import fitz  # type: ignore[import-not-found]

        with fitz.open(pdf_path) as doc:
            return "\n\n".join(page.get_text("text") for page in doc).strip()
    except ImportError:
        if shutil.which("pdftotext"):
            return subprocess.check_output(["pdftotext", str(pdf_path), "-"], text=True, encoding="utf-8", errors="replace").strip()
        raise RuntimeError("Install PyMuPDF (fitz) or pdftotext to review PDFs directly.")


def prepare_blank_bundle(
    target: Path,
    *,
    out_dir: Path | None = None,
    pdf_path: Path | None = None,
    dpi: int = 180,
) -> dict:
    """Materialize an isolated comment-stripped manuscript bundle + optional rendered page PNGs."""
    target = target.expanduser().resolve(strict=True)
    bundle_dir = out_dir.expanduser().resolve() if out_dir else Path(tempfile.mkdtemp(prefix="rds_blank_review_"))
    bundle_dir.mkdir(parents=True, exist_ok=True)
    pages_dir = bundle_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)

    source_files: list[str] = []
    manuscript_path = bundle_dir / "paper.tex"
    if target.is_file() and target.suffix.lower() == ".pdf":
        manuscript_path = bundle_dir / "paper.txt"
        content, source_files = _extract_pdf_text(target) + "\n", [target.name]
    elif target.is_file() and target.suffix.lower() == ".tex":
        raw = target.read_text(encoding="utf-8-sig", errors="replace")
        content, source_files = _expand_tex_inputs(raw, base_dirs=[target.parent], seen={target}), [target.name]
    elif target.is_file():
        manuscript_path = bundle_dir / f"paper{target.suffix.lower() or '.txt'}"
        content, source_files = target.read_text(encoding="utf-8-sig", errors="replace"), [target.name]
    else:
        cands = sorted(target.glob("*.tex")) or (sorted((target / "latex").glob("*.tex")) if (target / "latex").is_dir() else [])
        main_tex = next((p for p in cands if not p.name.endswith("_zh.tex")), cands[0] if cands else None)
        if main_tex:
            raw = main_tex.read_text(encoding="utf-8-sig", errors="replace")
            bases = [main_tex.parent, *(d for d in (target / "latex", target) if d.is_dir())]
            content = _expand_tex_inputs(raw, base_dirs=bases, seen={main_tex.resolve()})
            source_files = [main_tex.relative_to(target).as_posix()]
        else:
            sec_dir = next((d for d in (target / "sections_en", target / "latex/sections_en", target / "sections_zh") if d.is_dir()), None)
            if sec_dir and (stex := sorted(sec_dir.glob("*.tex"))):
                content = "\n\n".join(strip_tex_comments(p.read_text(encoding="utf-8-sig", errors="replace")).strip() for p in stex) + "\n"
                source_files = [p.relative_to(target).as_posix() for p in stex]
            else:
                pdfs = sorted(target.glob("*.pdf"))
                first_pdf = next((p for p in pdfs if not p.name.lower().endswith("_zh.pdf")), pdfs[0] if pdfs else None)
                if not first_pdf:
                    raise ValueError(f"no .tex or .pdf manuscript found under {target}")
                manuscript_path = bundle_dir / "paper.txt"
                content, source_files = _extract_pdf_text(first_pdf) + "\n", [first_pdf.relative_to(target).as_posix()]

    manuscript_path.write_text(content, encoding="utf-8")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]

    eff_pdf = pdf_path.expanduser().resolve() if pdf_path else None
    if eff_pdf is None:
        if target.is_file() and target.suffix.lower() == ".pdf":
            eff_pdf = target
        elif target.is_file() and target.with_suffix(".pdf").is_file():
            eff_pdf = target.with_suffix(".pdf")
        elif target.is_dir():
            pc = sorted(target.glob("*.pdf")) + (sorted((target / "latex").glob("*.pdf")) if (target / "latex").is_dir() else [])
            eff_pdf = next((p for p in pc if not p.name.lower().endswith("_zh.pdf")), pc[0] if pc else None)

    rendered_pages = 0
    if eff_pdf and eff_pdf.is_file():
        try:
            import fitz  # type: ignore[import-not-found]

            with fitz.open(eff_pdf) as doc:
                for idx, page in enumerate(doc, 1):
                    page.get_pixmap(dpi=dpi, alpha=False).save(pages_dir / f"page-{idx:02d}.png")
                rendered_pages = len(doc)
        except ImportError:
            if shutil.which("pdftoppm"):
                subprocess.run(["pdftoppm", "-png", "-r", str(dpi), str(eff_pdf), str(pages_dir / "page")], check=False, capture_output=True)
                rendered_pages = len(list(pages_dir.glob("page-*.png")))

    manifest = {
        "bundle_dir": str(bundle_dir),
        "manuscript_file": str(manuscript_path),
        "manuscript_sha256": digest,
        "source_files": source_files,
        "pages_dir": str(pages_dir),
        "rendered_pages": rendered_pages,
        "dpi": dpi,
    }
    (bundle_dir / "bundle_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def collect_manuscript(target: Path, *, max_chars: int = 120_000) -> tuple[str, str, list[str]]:
    """Load clean manuscript text, 16-char sha256 digest, and source file list."""
    with tempfile.TemporaryDirectory(prefix="rds_col_") as td:
        m = prepare_blank_bundle(target, out_dir=Path(td), dpi=72)
        text = Path(m["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            text = text[:max_chars] + "\n\n[TRUNCATED]"
        return text, str(m["manuscript_sha256"]), list(m["source_files"])


def extract_pitch_excerpt(text: str, *, max_chars: int = 9000) -> str:
    """Slice Page-1 framing (title, abstract, introduction) for Gate 1 cold-read."""
    m = re.search(r"\\section\*?\{(?:Related|Background|Preliminar|Method|Setup|Approach)", text, re.I)
    cut = text[: m.start()] if m and m.start() > 600 else text[:max_chars]
    return cut[:max_chars].strip()


def extract_json_payload(raw: str) -> dict | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    for cand in (raw, *(m.group(1) for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.S))):
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    s, e = raw.find("{"), raw.rfind("}")
    if s >= 0 and e > s:
        try:
            obj = json.loads(raw[s : e + 1])
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    return None


def _as_str_list(val) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    return [str(val).strip()] if isinstance(val, str) and val.strip() else []


def _normalize_review(obj: dict, persona: str) -> dict | None:
    try:
        s6 = float(obj.get("score_6"))
    except (TypeError, ValueError):
        return None
    if not (1.0 <= s6 <= 6.0):
        return None
    blockers = []
    for b in (obj.get("blockers") or []):
        if isinstance(b, dict) and str(b.get("issue") or "").strip():
            sev = str(b.get("severity") or "major").lower()
            kind = str(b.get("kind") or "evidence").lower()
            blockers.append({
                "severity": sev if sev in _SEV_RANK else "major",
                "kind": kind if kind in _KIND_RANK else "evidence",
                "location": str(b.get("location") or "").strip(),
                "issue": str(b.get("issue") or "").strip(),
                "fix": str(b.get("fix") or "").strip(),
            })
    summary = str(obj.get("summary") or "").strip()
    strengths = _as_str_list(obj.get("strengths"))
    weaknesses = _as_str_list(obj.get("weaknesses"))
    if not (summary or strengths or weaknesses or blockers):
        return None
    return {
        "persona": persona,
        "score_6": round(s6, 2),
        "confidence": int(obj.get("confidence") or 3),
        "claim_alignment": str(obj.get("claim_alignment") or "partial").lower(),
        "summary": summary,
        "strengths": strengths,
        "weaknesses": weaknesses,
        "blockers": blockers,
        "manuscript_sha": str(obj.get("manuscript_sha") or ""),
    }


def build_triage(reviews: list[dict]) -> dict:
    """Split blockers into [EVIDENCE] vs [STORY/PROSE] and recommend next gate."""
    ev, prose = [], []
    for r in reviews:
        if not r.get("ok"):
            continue
        for b in (r.get("blockers") or []):
            (ev if b.get("kind") == "evidence" else prose).append(b)
    fatal_ev = [b for b in ev if b.get("severity") in ("fatal", "major")]
    gate = "return_to_experiment_loop" if fatal_ev else ("prose_polish" if prose else "ready_to_freeze")
    return {
        "recommended_gate": gate,
        "evidence_blockers": ev,
        "prose_blockers": prose,
        "counts": {"evidence": len(ev), "prose": len(prose), "fatal_or_major_evidence": len(fatal_ev)},
    }


def _taste_header() -> str:
    block = rds_taste.build_taste_block(compact=True, anchor_limit=2)
    return f"\n\nScientific Taste Constitution (apply rigorously):\n{block}\n" if block else ""


def build_prompt(text: str, *, venue: str = "ICML", persona: str = "calibrated", focus: str = "") -> str:
    return (
        f"You are an independent blind {venue} reviewer (persona={persona}). Evaluate ONLY the manuscript below.\n"
        "Apply readable clinical precision: flag both salesmanship/hype and opaque jargon; reward plain, exact causal mechanism and candid failure boundaries.\n"
        f"{_taste_header()}"
        f"{f'Extra focus: {focus}' if focus else ''}\n"
        "Return STRICT JSON only:\n"
        '{"score_6": 1-6, "confidence": 1-5, "claim_alignment": "supported|partial|overclaimed", '
        '"summary": "...", "strengths": [...], "weaknesses": [...], '
        '"blockers": [{"severity": "fatal|major|minor", "kind": "evidence|presentation", "location": "...", "issue": "...", "fix": "..."}]}\n\n'
        f"--- MANUSCRIPT ---\n{text}\n--- END ---"
    )


def build_pitch_prompt(excerpt: str, *, venue: str = "ICML") -> str:
    return (
        f"Cold-read Gate 1 Pitch Check for {venue}. Read ONLY the Page-1 framing below and return STRICT JSON:\n"
        f"{_taste_header()}"
        '{"plain_essence": "1-sentence core claim", "paper_shape": "...", "ready_to_draft": true|false, '
        '"exhibit_gaps": ["missing core proof/ablation/table"], "framing_risks": [...]}\n\n'
        f"--- PAGE 1 ---\n{excerpt}\n--- END ---"
    )


def build_compare_prompt(text_a: str, text_b: str, *, venue: str = "ICML", focus: str = "") -> str:
    return (
        f"Blind side-by-side {venue} comparison of Manuscript A vs Manuscript B. Prefer readable clinical precision AND strict factual soundness (penalize both hype and dense jargon).\n"
        f"{_taste_header()}"
        f"{f'Focus: {focus}' if focus else ''}\n"
        "Return STRICT JSON only:\n"
        '{"winner": "A|B|tie", "soundness_winner": "A|B|tie", "clarity_winner": "A|B|tie", '
        '"soundness_regression_in": "none|A|B", "reasons": [...]}\n\n'
        f"=== MANUSCRIPT A ===\n{text_a}\n\n=== MANUSCRIPT B ===\n{text_b}\n=== END ==="
    )


def _call_reviewer(prompt: str, *, cwd: Path, model: str, effort: str, out_file: Path, timeout: int, runner) -> tuple[bool, str]:
    backend = rds_profile.detect_provider_backend()
    cmd = rds_profile.build_codex_exec_cmd(cwd=cwd, model=model, effort=effort, sandbox="read-only", out_file=out_file, ephemeral=True, backend=backend)
    win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
    try:
        proc = rds_profile.run_agent_exec(
            cmd, prompt=prompt, cwd=cwd, model=model, effort=effort, sandbox="read-only", out_file=out_file,
            timeout=timeout, runner=runner, backend=backend, capture_output=True, text=True, encoding="utf-8",
            errors="replace", env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), **win_kw,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:400]
    raw = out_file.read_text(encoding="utf-8-sig", errors="replace") if out_file.is_file() else (proc.stdout or "")
    return True, raw


def _check_cross_family_lineage(primary_model: str, cross_model: str) -> tuple[str, str, bool, str | None]:
    l1 = rds_profile.model_lineage(primary_model, skill="paper-write")
    l2 = rds_profile.model_lineage(cross_model, skill="paper-write")
    indep = bool(l1 and l2 and l1 != l2)
    warn = None if indep else f"WARNING: cross-family lineage ({primary_model}:{l1 or 'unknown'} vs {cross_model}:{l2 or 'unknown'}) not confirmed distinct."
    return l1, l2, indep, warn


def run_pitch(target: Path, *, out_dir: Path, venue: str, model: str, effort: str, timeout: int, runner=None, dry_run: bool = False) -> dict:
    text, sha, srcs = collect_manuscript(target)
    excerpt = extract_pitch_excerpt(text)
    prompt = build_pitch_prompt(excerpt, venue=venue)
    out_dir.mkdir(parents=True, exist_ok=True)
    if dry_run:
        res = {"mode": "pitch", "dry_run": True, "manuscript_sha": sha, "sources": srcs, "prompt_chars": len(prompt)}
        (out_dir / "pitch_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return res
    ok, raw = _call_reviewer(prompt, cwd=target.parent if target.is_file() else target, model=model, effort=effort, out_file=out_dir / "pitch_raw.json", timeout=timeout, runner=runner)
    parsed = extract_json_payload(raw) if ok else None
    pitch = parsed if isinstance(parsed, dict) else {"plain_essence": "", "ready_to_draft": False, "exhibit_gaps": [raw or "invalid JSON"]}
    res = {"mode": "pitch", "ok": bool(ok and parsed), "manuscript_sha": sha, "model": model, "sources": srcs, "pitch": pitch}
    (out_dir / "pitch_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


def run_compare(
    candidate: Path, baseline: Path, *, out_dir: Path, venue: str = "ICML", model: str = "", effort: str = "high",
    rounds: int = 3, seed: int = 42, focus: str = "", timeout: int = 240, runner=None, dry_run: bool = False,
) -> dict:
    cand_txt, cand_sha, _ = collect_manuscript(candidate)
    base_txt, base_sha, _ = collect_manuscript(baseline)
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    trials, wins_cand, wins_base, ties, regressions = [], 0, 0, 0, 0
    for idx in range(1, max(1, rounds) + 1):
        swapped = bool(rng.getrandbits(1))
        a_txt, b_txt = (cand_txt, base_txt) if not swapped else (base_txt, cand_txt)
        prompt = build_compare_prompt(a_txt, b_txt, venue=venue, focus=focus)
        if dry_run:
            trials.append({"round": idx, "swapped": swapped, "dry_run": True})
            continue
        ok, raw = _call_reviewer(prompt, cwd=out_dir, model=model, effort=effort, out_file=out_dir / f"cmp_{idx}.json", timeout=timeout, runner=runner)
        parsed = extract_json_payload(raw) if ok else None
        if not parsed:
            trials.append({"round": idx, "swapped": swapped, "ok": False, "error": raw[:200]})
            continue
        def _unmap(lbl: str) -> str:
            u = str(lbl or "tie").strip().upper()
            if u == "A":
                return "candidate" if not swapped else "baseline"
            if u == "B":
                return "baseline" if not swapped else "candidate"
            return "tie"
        w = _unmap(parsed.get("winner"))
        reg = _unmap(parsed.get("soundness_regression_in")) if str(parsed.get("soundness_regression_in", "none")).lower() != "none" else "none"
        wins_cand += int(w == "candidate")
        wins_base += int(w == "baseline")
        ties += int(w == "tie")
        regressions += int(reg == "candidate")
        trials.append({"round": idx, "ok": True, "swapped": swapped, "winner": w, "soundness_regression": reg, "reasons": _as_str_list(parsed.get("reasons"))})
    verdict = "dry_run" if dry_run else ("revert_soundness_regression" if regressions > 0 else ("keep_candidate" if wins_cand > wins_base else "keep_baseline"))
    res = {
        "mode": "compare", "verdict": verdict, "candidate_sha": cand_sha, "baseline_sha": base_sha,
        "counts": {"candidate": wins_cand, "baseline": wins_base, "tie": ties, "candidate_soundness_regressions": regressions},
        "trials": trials,
    }
    (out_dir / "compare_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


def run_panel(
    target: Path, *, out_dir: Path, venue: str = "ICML", model: str = "", cross_family: bool = False,
    cross_model: str = "", freeze: bool = False, effort: str = "high", focus: str = "",
    timeout: int = 240, runner=None, dry_run: bool = False,
) -> dict:
    text, sha, srcs = collect_manuscript(target)
    out_dir.mkdir(parents=True, exist_ok=True)
    primary = model or rds_profile.role_model("independent-reviewer", skill="paper-write")
    personas = [("fair", primary, "primary")]
    lineage_info = None
    if cross_family or freeze:
        cm = cross_model or rds_profile.role_model("cross-family-reviewer", skill="paper-write")
        l1, l2, indep, warn = _check_cross_family_lineage(primary, cm)
        lineage_info = {"primary_lineage": l1, "cross_lineage": l2, "independent": indep, "warning": warn}
        personas.append(("strict", cm, "cross_family"))
    if dry_run:
        res = {"mode": "review", "dry_run": True, "manuscript_sha": sha, "sources": srcs, "personas": [p[0] for p in personas], "lineage": lineage_info}
        (out_dir / "panel_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return res

    reviews = []
    cwd = target.parent if target.is_file() else target
    for persona, mdl, slot in personas:
        prompt = build_prompt(text, venue=venue, persona=persona, focus=focus)
        ok, raw = _call_reviewer(prompt, cwd=cwd, model=mdl, effort=effort, out_file=out_dir / f"review_{persona}.json", timeout=timeout, runner=runner)
        parsed = extract_json_payload(raw) if ok else None
        norm = _normalize_review(parsed, persona) if parsed else None
        if norm:
            norm.update(ok=True, model_used=mdl, family_slot=slot, manuscript_sha=sha)
            reviews.append(norm)
        else:
            reviews.append({"persona": persona, "ok": False, "model_used": mdl, "family_slot": slot, "error": raw[:300]})
    ok_scores = [r["score_6"] for r in reviews if r.get("ok")]
    triage = build_triage(reviews)
    res = {
        "mode": "freeze" if freeze else "review",
        "ok": bool(ok_scores),
        "manuscript_sha": sha,
        "sources": srcs,
        "consensus_score_6": round(sum(ok_scores) / len(ok_scores), 2) if ok_scores else None,
        "lineage": lineage_info,
        "triage": triage,
        "reviews": reviews,
    }
    (out_dir / "panel_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Unified Gate 1-3 blind conference review engine.")
    ap.add_argument("target", type=Path, help="Manuscript directory, .tex, or .pdf")
    ap.add_argument("--mode", choices=("review", "pitch", "freeze"), default="review")
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--venue", default="ICML")
    ap.add_argument("--model", default="")
    ap.add_argument("--cross-family", action="store_true")
    ap.add_argument("--cross-model", default="")
    ap.add_argument("--compare", type=Path, default=None, help="Baseline manuscript to compare against")
    ap.add_argument("--n", type=int, default=3, help="Number of randomized AB rounds")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--effort", default="high")
    ap.add_argument("--focus", default="")
    ap.add_argument("--timeout", type=int, default=240)
    ap.add_argument("--blank-bundle", action="store_true")
    ap.add_argument("--dpi", type=int, default=180)
    ap.add_argument("--pdf", type=Path, default=None)
    ap.add_argument("--skip-pitch", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if args.blank_bundle:
        m = prepare_blank_bundle(args.target, out_dir=args.out_dir, pdf_path=args.pdf, dpi=args.dpi)
        print(json.dumps(m, ensure_ascii=False, indent=2))
        return 0
    out_dir = args.out_dir or Path(tempfile.mkdtemp(prefix="rds_review_"))
    model = args.model or rds_profile.role_model("independent-reviewer", skill="paper-write")
    if args.compare:
        res = run_compare(args.target, args.compare, out_dir=out_dir, venue=args.venue, model=model, effort=args.effort, rounds=args.n, seed=args.seed, focus=args.focus, timeout=args.timeout, dry_run=args.dry_run)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 1 if res.get("verdict") == "revert_soundness_regression" else 0
    if args.mode == "pitch":
        res = run_pitch(args.target, out_dir=out_dir, venue=args.venue, model=model, effort=args.effort, timeout=args.timeout, dry_run=args.dry_run)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if (args.dry_run or res.get("ok")) else 1
    res = run_panel(args.target, out_dir=out_dir, venue=args.venue, model=model, cross_family=args.cross_family, cross_model=args.cross_model, freeze=(args.mode == "freeze"), effort=args.effort, focus=args.focus, timeout=args.timeout, dry_run=args.dry_run)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if (args.dry_run or res.get("ok")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
