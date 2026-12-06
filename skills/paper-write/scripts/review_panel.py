"""Run a blind 6-point conference review (1 LLM call default) with optional cross-family calibration.

Default mode (`--personas calibrated`, 1 LLM call) uses the native 1-6 scale
(`6=Strong Accept, 5=Accept, 4=Weak Accept, 3=Weak Reject, 2=Reject, 1=Strong Reject`) and returns
a 5-part structured JSON review: `plain_essence`, `core_contributions` vs `clutter_or_distractions`,
`score_6`/`decision`/`why_this_score`/`claim_alignment` (+ `undersold_points`), `<=3` macro `blockers`,
and `top_focus_edit` + `one_lever_for_plus_one`.

    python skills/paper-write/scripts/review_panel.py <paper.pdf|paper_dir> --out-dir <out> [--venue ICML] [--cross-family]
    python skills/paper-write/scripts/review_panel.py <paper_dir> --out-dir <out> --personas fair,hostile
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

sys.dont_write_bytecode = True
ROOT_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(ROOT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(ROOT_SCRIPTS))
import rds_profile  # noqa: E402

SCORE6_DECISION = {6: "Strong Accept", 5: "Accept", 4: "Weak Accept", 3: "Weak Reject", 2: "Reject", 1: "Strong Reject"}
CLAIM_ALIGNMENTS = ("matched", "overclaimed", "undersold")
BLOCKER_KINDS = ("factual_defect", "missing_evidence", "clarity")
SEVERITIES = ("fatal", "major", "minor")
MAX_BUNDLE_CHARS, DEFAULT_PERSONAS = 90000, ("calibrated",)

PERSONAS: dict[str, tuple[str, str]] = {
    "calibrated": ("Calibrated Conference Reviewer (1-6 Scale)",
                   "Calibrated {venue} senior reviewer on the 1-6 scale (6=Strong Accept .. 1=Strong Reject). Strip packaging first, anchor on exact table/control numbers, enforce symmetric Claim == Evidence (overclaims and underselling), and list at most 3 concrete macro blockers."),
    "fair": ("Evidence-Driven Reviewer (1-6 Scale)",
             "Strict, fair {venue} reviewer on the 1-6 scale judging solely from verified evidence: matched baselines (supervision, compute/wall-clock, trivial controls), seed counts/CIs, theorem assumptions, and Claim == Evidence."),
    "hostile": ("Adversarial Stress-Test Reviewer (1-6 Scale)",
                "Skeptical, adversarial {venue} reviewer on the 1-6 scale hunting for fatal flaws: shortcuts, missing strong baselines, unstated assumptions, numerical contradictions, and failure regimes, with minimal falsifiable fixes."),
    "friendly": ("Constructive Champion Reviewer (1-6 Scale)",
                 "Constructive senior {venue} reviewer on the 1-6 scale identifying what stands out, checking whether Abstract/Intro foreground the strongest verified result, and naming the smallest fixes for +1."),
}

_TEX_INPUT_RE = re.compile(r"(?<!\\)%[^\n]*|\\(?:input|include)\{([^}]+)\}")
_TABLE_OR_THM_RE = re.compile(r"\\begin\{(?:table\*?|tabular\*?|threeparttable|proposition|theorem|lemma)\}[\s\S]{0,6000}?\\end\{(?:table\*?|tabular\*?|threeparttable|proposition|theorem|lemma)\}", re.I)
_WORD_RE = re.compile(r"[a-z0-9]{3,}|[\u4e00-\u9fff]{2,}", re.I)
_STOP = frozenset({"the", "and", "for", "that", "with", "this", "from", "are", "was", "were", "have", "has", "not", "into", "over"})
_SEV_RANK = {"fatal": 0, "major": 1, "minor": 2}
_KIND_RANK = {"factual_defect": 0, "missing_evidence": 1, "clarity": 2}


def strip_tex_comments(text: str) -> str:
    """Strip unescaped LaTeX `%` comments while preserving `\\%` and paragraph blank lines."""
    out: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            out.append("")
            continue
        cleaned = re.sub(r"(?<!\\)(?:\\\\)*%.*", lambda m: m.group(0)[: m.group(0).find("%")], line).rstrip()
        if cleaned:
            out.append(cleaned)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip() + "\n"


def _expand_tex_inputs(text: str, *, base_dirs: list[Path], seen: set[Path], depth: int = 0, strip_comments: bool = False) -> str:
    if depth >= 4:
        return strip_tex_comments(text) if strip_comments else text
    work = strip_tex_comments(text) if strip_comments else text

    def _repl(m: re.Match) -> str:
        rel = (m.group(1) or "").strip()
        if not rel:
            return m.group(0)
        for base in base_dirs:
            for name in ([rel] if rel.endswith(".tex") else [f"{rel}.tex", rel]):
                cand = (base / name).resolve()
                if cand.is_file() and cand not in seen:
                    inc = cand.read_text(encoding="utf-8-sig", errors="replace")
                    body = _expand_tex_inputs(
                        inc,
                        base_dirs=[cand.parent, *base_dirs],
                        seen=seen | {cand},
                        depth=depth + 1,
                        strip_comments=strip_comments,
                    )
                    if strip_comments:
                        return f"\n{body.rstrip()}\n"
                    return f"\n% --- BEGIN \\input{{{rel}}} ---\n{body.rstrip()}\n% --- END \\input{{{rel}}} ---\n"
        return m.group(0)

    expanded = _TEX_INPUT_RE.sub(_repl, work)
    return re.sub(r"\n{3,}", "\n\n", expanded).strip() + "\n" if strip_comments else expanded


def prepare_blank_bundle(
    target: Path,
    *,
    out_dir: Path | None = None,
    pdf_path: Path | None = None,
    dpi: int = 180,
) -> dict:
    """Materialize a hermetically isolated blank-context bundle (comment-stripped source + page PNGs)."""
    target = target.expanduser().resolve(strict=True)
    bundle_dir = (out_dir.expanduser().resolve() if out_dir else Path(tempfile.mkdtemp(prefix="rds_blank_review_")))
    bundle_dir.mkdir(parents=True, exist_ok=True)
    pages_dir = bundle_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)

    source_files: list[str] = []
    manuscript_path = bundle_dir / "paper.tex"
    if target.is_file() and target.suffix.lower() == ".pdf":
        manuscript_path = bundle_dir / "paper.txt"
        content = _extract_pdf_text(target) + "\n"
        source_files = [target.name]
    elif target.is_file() and target.suffix.lower() == ".tex":
        raw = target.read_text(encoding="utf-8-sig", errors="replace")
        content = _expand_tex_inputs(raw, base_dirs=[target.parent], seen={target}, strip_comments=True)
        source_files = [target.name]
    elif target.is_file():
        manuscript_path = bundle_dir / f"paper{target.suffix.lower() or '.txt'}"
        content = target.read_text(encoding="utf-8-sig", errors="replace")
        source_files = [target.name]
    else:
        tex_top = sorted(target.glob("*.tex"))
        main_tex = next((p for p in tex_top if not p.name.endswith("_zh.tex")), tex_top[0] if tex_top else None)
        if main_tex is None and (target / "latex").is_dir():
            ltex = sorted((target / "latex").glob("*.tex"))
            main_tex = next((p for p in ltex if not p.name.endswith("_zh.tex")), ltex[0] if ltex else None)
        if main_tex is not None:
            raw = main_tex.read_text(encoding="utf-8-sig", errors="replace")
            base_dirs = [main_tex.parent, *(d for d in (target / "latex", target) if d.is_dir())]
            content = _expand_tex_inputs(raw, base_dirs=base_dirs, seen={main_tex.resolve()}, strip_comments=True)
            source_files = [main_tex.relative_to(target).as_posix()]
        else:
            sec_dir = next((d for d in (target / "sections_en", target / "latex/sections_en", target / "sections_zh") if d.is_dir()), None)
            if sec_dir and (sec_tex := sorted(sec_dir.glob("*.tex"))):
                parts = [strip_tex_comments(p.read_text(encoding="utf-8-sig", errors="replace")).strip() for p in sec_tex]
                content = "\n\n".join(parts) + "\n"
                source_files = [p.relative_to(target).as_posix() for p in sec_tex]
            else:
                pdfs = sorted(target.glob("*.pdf"))
                first_pdf = next((p for p in pdfs if not p.name.lower().endswith("_zh.pdf")), pdfs[0] if pdfs else None)
                if first_pdf is None:
                    raise ValueError(f"no .tex or .pdf manuscript found under {target}")
                manuscript_path = bundle_dir / "paper.txt"
                content = _extract_pdf_text(first_pdf) + "\n"
                source_files = [first_pdf.relative_to(target).as_posix()]

    manuscript_path.write_text(content, encoding="utf-8")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]

    eff_pdf = pdf_path.expanduser().resolve() if pdf_path else None
    if eff_pdf is None:
        if target.is_file() and target.suffix.lower() == ".pdf":
            eff_pdf = target
        elif target.is_file() and target.with_suffix(".pdf").is_file():
            eff_pdf = target.with_suffix(".pdf")
        elif target.is_dir():
            cands = sorted(target.glob("*.pdf")) + (sorted((target / "latex").glob("*.pdf")) if (target / "latex").is_dir() else [])
            eff_pdf = next((p for p in cands if not p.name.lower().endswith("_zh.pdf")), cands[0] if cands else None)

    rendered_pages = 0
    if eff_pdf is not None and eff_pdf.is_file():
        try:
            import fitz  # type: ignore[import-not-found]

            with fitz.open(eff_pdf) as doc:
                for idx, page in enumerate(doc, 1):
                    page.get_pixmap(dpi=dpi, alpha=False).save(pages_dir / f"page-{idx:02d}.png")
                rendered_pages = len(doc)
        except ImportError:
            if shutil.which("pdftoppm"):
                subprocess.run(
                    ["pdftoppm", "-png", "-r", str(dpi), str(eff_pdf), str(pages_dir / "page")],
                    check=False,
                    capture_output=True,
                )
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


def _extract_pdf_text(pdf_path: Path) -> str:
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:
        raise RuntimeError("reading .pdf manuscripts requires PyMuPDF (`pip install pymupdf`)") from exc
    pages, has_text = [], False
    with fitz.open(pdf_path) as doc:
        n = len(doc)
        for i, page in enumerate(doc, 1):
            body = page.get_text("text").strip()
            has_text = has_text or bool(body)
            pages.append(f"\n--- [PDF Page {i}/{n}] ---\n{body}\n" if body else f"\n--- [PDF Page {i}/{n}: image-only / 0 extractable text chars] ---\n")
    text = "".join(pages).strip()
    if not has_text or not text:
        raise ValueError(f"extracted PDF text is empty for {pdf_path}")
    return text


def collect_manuscript(target: Path, *, max_chars: int = MAX_BUNDLE_CHARS, strip_comments: bool = False) -> tuple[str, list[str], str]:
    """Assemble manuscript text from a .pdf/.tex/.md file or directory -> (text, files, sha256[:16])."""
    target = target.resolve()
    files: list[Path] = [target] if target.is_file() else []
    if target.is_dir():
        for cand in (target / "sections_en", target / "latex/sections_en", target / "sections_zh", target / "latex/sections_zh"):
            if cand.is_dir() and (any(cand.glob("*.tex")) or any(cand.glob("*.md"))):
                files = sorted(cand.glob("*.tex")) or sorted(cand.glob("*.md"))
                break
        if not files:
            tex, pdfs = sorted(target.glob("*.tex")), sorted(target.glob("*.pdf"))
            files = ([p for p in tex if not p.name.endswith("_zh.tex")] or tex or sorted(target.glob("*.md"))
                     or [p for p in pdfs if not p.name.lower().endswith("_zh.pdf")] or pdfs)
    if not files:
        raise ValueError(f"no manuscript .pdf/.tex/.md files found under {target}")

    base_dirs = [target.parent] if target.is_file() else [d for d in (target / "latex", target) if d.is_dir()]
    chunks, tails, rel_names, h, total = [], [], [], hashlib.sha256(), 0
    for f in files:
        raw_bytes = f.read_bytes()
        h.update(f.name.encode("utf-8") + raw_bytes)
        if f.suffix.lower() == ".pdf":
            raw = _extract_pdf_text(f)
        else:
            raw = raw_bytes.decode("utf-8-sig", errors="replace")
            if f.suffix.lower() == ".tex":
                raw = _expand_tex_inputs(
                    raw,
                    base_dirs=[f.parent, *base_dirs],
                    seen={f.resolve()},
                    strip_comments=strip_comments,
                )
                h.update(raw.encode("utf-8"))
        rel = f.name if target.is_file() else f.relative_to(target).as_posix()
        rel_names.append(rel)
        hdr = f"\n===== FILE: {rel} =====\n"
        if total + len(hdr) + len(raw) <= max_chars:
            chunks.append(hdr + raw)
            total += len(hdr) + len(raw)
        else:
            keep = max(0, max_chars - total - len(hdr))
            if keep:
                chunks.append(hdr + raw[:keep] + "\n...[truncated]...")
            tails.append(raw[keep:])
            total = max_chars

    if tails:
        late, used = [], 0
        for m in _TABLE_OR_THM_RE.finditer("\n".join(tails)):
            if used + len(blk := m.group(0).strip()) > 10000:
                break
            late.append(blk)
            used += len(blk)
        if late:
            chunks.append("\n===== LATE TABLES & THEOREMS (EXTRACTED PAST TRUNCATION) =====\n" + "\n\n".join(late))
    return "".join(chunks).strip(), rel_names, h.hexdigest()[:16]


def _discover_story_spine(target: Path, repo: Path) -> str:
    for root in (target if target.is_dir() else target.parent, repo):
        for cand in (root / "NOTEBOOK.md", root.parent / "NOTEBOOK.md"):
            try:
                if cand.is_file() and (txt := cand.read_text(encoding="utf-8-sig", errors="replace").strip()):
                    return txt[:1500]
            except OSError:
                continue
    return ""


def build_prompt(persona: str, manuscript: str, *, venue: str, sha: str, focus: str = "", story_spine: str = "") -> str:
    label, stance_tpl = PERSONAS[persona]
    spine = f"\nAuthor context (NOTEBOOK.md):\n{story_spine}\n" if story_spine else ""
    extra = f"\nAdditional focus question (still inspect the full paper independently): {focus}\n" if focus else ""
    return (
        f"Role: {label} (read-only blind review; never edit files).\n{stance_tpl.format(venue=venue)}\n{spine}{extra}\n"
        "Complete these 5 parts in order before writing JSON:\n"
        "  1. `plain_essence`: 2-3 jargon-free sentences stating what concrete problem the paper solves and how.\n"
        "  2. `core_contributions` vs `clutter_or_distractions`: 1-2 load-bearing contributions vs packaging/distractions to trim.\n"
        "  3. `score_6` (1..6: 6=Strong Accept, 5=Accept, 4=Weak Accept, 3=Weak Reject, 2=Reject, 1=Strong Reject), `decision`, "
        "`confidence_5` (1..5), `why_this_score` (anchored on exact table/control numbers), and `claim_alignment` "
        "(`matched|overclaimed|undersold`) with plain-language `undersold_points` if tables/theorems exceed the Abstract/Intro pitch.\n"
        "  4. `blockers` (AT MOST 3 concrete macro items): `kind` (`factual_defect|missing_evidence|clarity`), `severity` (`fatal|major|minor`), "
        "`location`, `issue`, `minimal_fix`. Fix factual bugs directly; keep scope caveats in §7 Limitations rather than cluttering Abstract/Conclusion.\n"
        "  5. `top_focus_edit` (single best subtraction/focus edit in Abstract/Intro) and `one_lever_for_plus_one` (single best experiment for +1 score, or \"None needed\").\n\n"
        "Output ONLY one valid JSON object matching this schema (no prose outside JSON):\n"
        f'{{\n  "persona": "{persona}", "venue": "{venue}", "manuscript_sha": "{sha}",\n'
        '  "plain_essence": "2-3 plain sentences explaining problem and mechanism.",\n'
        '  "core_contributions": ["1-2 load-bearing contributions"], "clutter_or_distractions": ["clutter to trim"],\n'
        '  "score_6": 5, "decision": "Strong Accept|Accept|Weak Accept|Weak Reject|Reject|Strong Reject", "confidence_5": 4,\n'
        '  "why_this_score": "Exact table/control numbers justifying the score.",\n'
        '  "claim_alignment": "matched|overclaimed|undersold", "undersold_points": [],\n'
        '  "blockers": [{"kind": "factual_defect|missing_evidence|clarity", "severity": "fatal|major|minor", '
        '"location": "section/table/eq", "issue": "...", "minimal_fix": "..."}],\n'
        '  "top_focus_edit": "Single best subtraction/focus edit in Abstract or Introduction.",\n'
        '  "one_lever_for_plus_one": "Single highest-value experiment for +1 score, or None needed."\n'
        f"}}\n\nMANUSCRIPT START:\n{manuscript}\nMANUSCRIPT END\n"
    )


def _parse_score(val: object) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return float(m.group(1)) if isinstance(val, str) and (m := re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)", val)) else None


def extract_json_payload(raw_text: str) -> dict | None:
    text = (raw_text or "").strip()
    for cand in reversed(re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)):
        try:
            if isinstance((obj := json.loads(cand)), dict):
                return obj
        except ValueError:
            pass
    dec, found, pos = json.JSONDecoder(), [], 0
    while text and (idx := text.find("{", pos)) >= 0:
        try:
            obj, end = dec.raw_decode(text, idx)
            if isinstance(obj, dict):
                found.append(obj)
                pos = end
                continue
        except ValueError:
            pass
        pos = idx + 1
    return next((o for o in reversed(found) if any(k in o for k in ("score_6", "decision", "blockers", "plain_essence", "persona"))), found[-1] if found else None)


def _as_str_list(val: object) -> list[str]:
    if not isinstance(val, list):
        return []
    return [t for x in val if (t := (x.strip() if isinstance(x, str) else (str(x.get("issue") or x.get("text") or x.get("point") or "").strip() if isinstance(x, dict) else "")))]


def _normalize_review(parsed: dict, persona: str) -> dict | None:
    s6 = _parse_score(parsed.get("score_6"))
    if s6 is None or not (1.0 <= s6 <= 6.0):
        return None
    plain_essence, why, decision = (str(parsed.get(k) or "").strip() for k in ("plain_essence", "why_this_score", "decision"))
    if not (decision or plain_essence or why):
        return None
    conf = _parse_score(parsed.get("confidence_5"))
    undersold = _as_str_list(parsed.get("undersold_points"))
    alignment = str(parsed.get("claim_alignment") or "").strip().lower()
    alignment = alignment if alignment in CLAIM_ALIGNMENTS else ("undersold" if undersold else "matched")

    blockers = sorted(
        ({"kind": k if (k := str(it.get("kind") or "clarity").strip().lower()) in BLOCKER_KINDS else "clarity",
          "severity": s if (s := str(it.get("severity") or "major").strip().lower()) in SEVERITIES else "major",
          "location": str(it.get("location") or "Manuscript").strip(), "issue": str(it["issue"]).strip(),
          "minimal_fix": str(it.get("minimal_fix") or "").strip()}
         for it in (parsed.get("blockers") if isinstance(parsed.get("blockers"), list) else [])
         if isinstance(it, dict) and str(it.get("issue") or "").strip()),
        key=lambda b: (_SEV_RANK[b["severity"]], _KIND_RANK[b["kind"]]),
    )
    return {
        "persona": persona, "venue": str(parsed.get("venue") or "").strip(),
        "manuscript_sha": str(parsed.get("manuscript_sha") or "").strip(), "plain_essence": plain_essence,
        "core_contributions": _as_str_list(parsed.get("core_contributions")),
        "clutter_or_distractions": _as_str_list(parsed.get("clutter_or_distractions")),
        "score_6": int(round(s6)) if abs(s6 - round(s6)) < 1e-6 else round(s6, 2),
        "decision": decision or SCORE6_DECISION[max(1, min(6, int(round(s6))))],
        "confidence_5": int(round(conf)) if (conf is not None and 1.0 <= conf <= 5.0) else None,
        "why_this_score": why, "claim_alignment": alignment, "undersold_points": undersold, "blockers": blockers,
        "top_focus_edit": str(parsed.get("top_focus_edit") or "").strip(),
        "one_lever_for_plus_one": str(parsed.get("one_lever_for_plus_one") or "").strip(),
    }


def _resolve_cross_family_model(raw_model: str) -> str:
    cand = (raw_model or "cross-family-reviewer").strip() or "cross-family-reviewer"
    resolved = rds_profile.role_model(cand, skill="paper-write")
    return (os.environ.get("RDS_CROSS_FAMILY_MODEL", "").strip() or resolved) if resolved == "cross-family-reviewer" else resolved


def _check_cross_family_lineage(primary_model: str, cross_model: str) -> tuple[str, str, bool, str | None]:
    l1 = rds_profile.model_lineage(primary_model, skill="paper-write")
    l2 = rds_profile.model_lineage(cross_model, skill="paper-write")
    indep = bool(l1 and l2 and l1 != l2)
    warn = (
        f"WARNING: primary ({primary_model}) and cross-family ({cross_model}) share identical vendor lineage '{l1}'; pass --cross-model for independent calibration."
        if (l1 and l2 and l1 == l2)
        else (None if indep else f"WARNING: cross-family lineage independence unverified (primary={primary_model}:{l1 or 'unknown'}, cross_family={cross_model}:{l2 or 'unknown'}); configure 'cross-family-reviewer' or pass --cross-model.")
    )
    return l1, l2, indep, warn


def _run_review(
    persona: str, prompt: str, *, repo: Path, model: str, effort: str, out_file: Path,
    timeout: int, runner, manuscript_sha: str, family_slot: str = "primary",
) -> dict:
    def _fail(msg: str, backup: bytes | None = None, **extra) -> dict:
        if backup is not None and not out_file.is_file():
            out_file.with_suffix(".prev.json").write_bytes(backup)
        return {"persona": persona, "family_slot": family_slot, "model_used": model, "ok": False, "error": msg, "report_file": str(out_file), **extra}

    backup = None
    try:
        if out_file.is_file():
            backup = out_file.read_bytes()
            out_file.unlink()
    except OSError:
        backup = None

    backend = rds_profile.detect_provider_backend()
    cmd = rds_profile.build_codex_exec_cmd(cwd=repo, model=model, effort=effort, sandbox="read-only", out_file=out_file, ephemeral=True, backend=backend)
    win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
    try:
        proc = rds_profile.run_agent_exec(
            cmd, prompt=prompt, cwd=repo, model=model, effort=effort, sandbox="read-only", out_file=out_file,
            timeout=timeout, runner=runner, backend=backend, capture_output=True, text=True, encoding="utf-8",
            errors="replace", env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), **win_kw,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return _fail(f"{type(exc).__name__}: {exc}", backup)
    if proc.returncode != 0:
        return _fail((proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:400], backup)

    raw = out_file.read_text(encoding="utf-8-sig", errors="replace") if out_file.is_file() else (proc.stdout or "")
    parsed = extract_json_payload(raw)
    if parsed is None:
        return _fail("reviewer did not return parseable JSON", raw_excerpt=raw[:400])
    if (norm := _normalize_review(parsed, persona)) is None:
        return _fail("reviewer returned incomplete JSON (requires valid score_6 in 1..6 and review content)", raw_excerpt=raw[:400])
    norm.update(manuscript_sha=manuscript_sha or norm["manuscript_sha"], family_slot=family_slot, model_used=model)
    out_file.write_text(json.dumps(norm, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {**norm, "ok": True, "report_file": str(out_file)}


def _token_set(text: str) -> set[str]:
    return {t.lower() for t in _WORD_RE.findall(text or "") if t.lower() not in _STOP}


def _compare_cross_family(
    primary_review: dict | None, cross_review: dict, *, primary_model: str, cross_model: str,
    l1: str, l2: str, lineage_independent: bool, lineage_warning: str | None,
) -> dict:
    p_ok, c_ok = bool(primary_review and primary_review.get("ok")), bool(cross_review.get("ok"))
    p_s6, c_s6 = (primary_review.get("score_6") if p_ok and primary_review else None), (cross_review.get("score_6") if c_ok else None)
    consensus_s6 = round((float(p_s6) + float(c_s6)) / 2.0, 2) if (p_s6 is not None and c_s6 is not None) else None
    delta_s6 = round(float(c_s6) - float(p_s6), 2) if (p_s6 is not None and c_s6 is not None) else None

    p_b, c_b = (list((primary_review or {}).get("blockers") or []) if p_ok else []), (list(cross_review.get("blockers") or []) if c_ok else [])
    p_toks, c_toks = [_token_set(f"{b['issue']} {b['location']}") for b in p_b], [_token_set(f"{b['issue']} {b['location']}") for b in c_b]
    pairs = sorted(
        ((len(tp & tc) / len(tp | tc), pi, ci) for pi, tp in enumerate(p_toks) for ci, tc in enumerate(c_toks) if (tp | tc) and (len(tp & tc) / len(tp | tc)) >= 0.28),
        key=lambda t: (-t[0], t[1], t[2]),
    )
    matched_p, matched_c, shared = set(), set(), []
    for sim, pi, ci in pairs:
        if pi not in matched_p and ci not in matched_c:
            matched_p.add(pi)
            matched_c.add(ci)
            pb, cb = p_b[pi], c_b[ci]
            chosen = cb if (_SEV_RANK[cb["severity"]], _KIND_RANK[cb["kind"]]) < (_SEV_RANK[pb["severity"]], _KIND_RANK[pb["kind"]]) else pb
            shared.append({**chosen, "similarity": round(sim, 2), "secondary_issue": cb["issue"]})

    primary_only, cross_only = [b for i, b in enumerate(p_b) if i not in matched_p], [b for i, b in enumerate(c_b) if i not in matched_c]
    p_align, c_align = ((primary_review or {}).get("claim_alignment") if p_ok else None), (cross_review.get("claim_alignment") if c_ok else None)
    divergences = ([f"Score gap of {delta_s6:+g} ({p_s6}/6 primary vs {c_s6}/6 secondary)."] if (delta_s6 is not None and abs(delta_s6) >= 1.0) else [])
    if p_align and c_align and p_align != c_align:
        divergences.append(f"Claim alignment differs: primary={p_align} vs secondary={c_align}.")
    for tag, items in (("Primary-only", primary_only), ("Secondary-only", cross_only)):
        divergences.extend(f"{tag} ({x['severity']} {x['kind']}): {x['issue']}" for x in items if x["severity"] in ("fatal", "major"))

    return {
        "enabled": True, "ok": c_ok, "primary_model": primary_model, "cross_model": cross_model,
        "lineages": {"primary": l1, "cross_family": l2}, "lineage_independent": lineage_independent,
        "warning": lineage_warning, "report_file": cross_review.get("report_file"),
        "primary": {"model": primary_model, "lineage": l1, "score_6": p_s6, "decision": (primary_review or {}).get("decision") if p_ok else "ERROR", "claim_alignment": p_align},
        "cross_family": {
            "model": cross_model, "lineage": l2, "ok": c_ok, "score_6": c_s6, "decision": cross_review.get("decision") if c_ok else "ERROR",
            "claim_alignment": c_align, "plain_essence": cross_review.get("plain_essence", "") if c_ok else "",
            "top_focus_edit": cross_review.get("top_focus_edit", "") if c_ok else "",
            "one_lever_for_plus_one": cross_review.get("one_lever_for_plus_one", "") if c_ok else "",
            "error": None if c_ok else cross_review.get("error"),
        },
        "consensus_score_6": consensus_s6, "score_delta_6": delta_s6,
        "shared_blockers": shared, "primary_only_blockers": primary_only, "cross_family_only_blockers": cross_only, "divergences": divergences,
    }


def _validate_prior_panel(prior_path: Path) -> dict:
    if not prior_path.is_file():
        raise ValueError(f"--prior-panel file not found: {prior_path}")
    try:
        data = json.loads(prior_path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise ValueError(f"--prior-panel is not valid JSON ({prior_path}): {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("reviews"), list):
        raise ValueError(f"--prior-panel must be a JSON object with a 'reviews' list: {prior_path}")
    return data


def _norm_target(raw: object) -> str:
    s = str(raw or "").strip()
    try:
        return os.path.normcase(str(Path(s).expanduser().resolve())) if s else ""
    except OSError:
        return os.path.normcase(s)


def _sibling_panels(out_dir: Path, *, target: Path | None, venue: str, model: str = "") -> list[tuple[str, int, Path]]:
    if not out_dir.parent.is_dir():
        return []
    out_res, want_t, want_v, want_m, found = out_dir.resolve(), (_norm_target(target) if target is not None else ""), venue.strip().lower(), model.strip().lower(), []
    for p in out_dir.parent.glob("*/panel_summary.json"):
        if p.parent.resolve() == out_res or not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("reviews"), list):
            continue
        if (want_t and _norm_target(data.get("target")) != want_t) or (want_v and str(data.get("venue") or "").strip().lower() not in ("", want_v)) or (want_m and str(data.get("model") or "").strip().lower() not in ("", want_m)):
            continue
        found.append((str(data.get("created_at") or ""), p.stat().st_mtime_ns, p))
    return sorted(found, key=lambda x: (x[0], x[1], str(x[2])))


def _evaluate_score_ratchet(reviews: list[dict], prior_path: Path | None, prior_data: dict | None = None) -> dict | None:
    if prior_path is None:
        return None
    prior_data = prior_data if prior_data is not None else _validate_prior_panel(prior_path)
    score_map = lambda rows: {str(r.get("persona")): sc for r in (rows or []) if isinstance(r, dict) and r.get("ok") and (sc := _parse_score(r.get("score_6"))) is not None}
    prior_s, curr_s = score_map(prior_data.get("reviews")), score_map(reviews)
    requested = {str(r.get("persona")) for r in reviews if isinstance(r, dict)}
    deltas, regressions, missing, compared = {}, [], [], 0
    for key in ("calibrated", "fair", "friendly"):
        if key in prior_s and (key in requested or not (requested & {"calibrated", "fair", "friendly"})):
            if key not in curr_s:
                missing.append(key)
            else:
                compared += 1
                deltas[key] = round(curr_s[key] - prior_s[key], 2)
                if curr_s[key] < prior_s[key]:
                    regressions.append(f"{key}: {prior_s[key]:g}/6 -> {curr_s[key]:g}/6")
        elif key in ("calibrated", "fair") and key in requested and key not in curr_s and prior_s:
            missing.append(key)
    if compared == 0 and not missing:
        p_anc, c_anc = prior_s.get("calibrated", prior_s.get("fair")), curr_s.get("calibrated", curr_s.get("fair"))
        if p_anc is not None and c_anc is not None:
            deltas["primary"] = round(c_anc - p_anc, 2)
            if c_anc < p_anc:
                regressions.append(f"primary: {p_anc:g}/6 -> {c_anc:g}/6")
    status = "FAIL" if regressions else ("INCOMPLETE" if missing else "PASS")
    return {"prior_file": str(prior_path), "prior_scores": prior_s, "current_scores": curr_s, "deltas": deltas,
            "regressions": regressions, "missing": missing, "status": status, "ok": status == "PASS"}


def _compute_stop_signal(reviews: list[dict], cross_review: dict | None, *, ok_all: bool, prior_rounds: int) -> dict:
    ok_reviews = [r for r in reviews if r.get("ok")] + ([cross_review] if (cross_review and cross_review.get("ok")) else [])
    blocking = [b for r in ok_reviews for b in (r.get("blockers") or []) if b.get("kind") in ("factual_defect", "missing_evidence") and b.get("severity") in ("fatal", "major")]
    misaligned = sorted({str(r.get("claim_alignment")) for r in ok_reviews if r.get("claim_alignment") != "matched"})
    ready, round_num = bool(ok_all and ok_reviews and not blocking and not misaligned), prior_rounds + 1
    advisory = (f"Round {round_num} ({prior_rounds} prior rounds): stop after round 2 unless fixing an explicit factual defect." if prior_rounds >= 2
                else ("Round 2: apply concrete fixes and stop after this round to avoid over-patching." if prior_rounds == 1 else None))
    reason = (
        "One or more reviewer calls failed; inspect errors before freezing." if not ok_all
        else ("0 fatal/major factual_defect or missing_evidence blockers and claim_alignment is matched." if ready
              else "Revise before freezing: " + "; ".join(([f"{len(blocking)} blocking factual_defect/missing_evidence item(s)"] if blocking else []) + ([f"claim_alignment={','.join(misaligned)}"] if misaligned else [])) + ".")
    )
    return {"ready_to_freeze": ready, "action": "freeze" if ready else "revise", "blocking_count": len(blocking),
            "round_number": round_num, "prior_rounds": prior_rounds, "round_advisory": advisory, "reason": reason}


def render_summary_md(summary: dict) -> str:
    stop = summary["stop_signal"]
    lines = [
        f"# Review Panel ({summary['venue']})", "",
        f"- Target: `{summary['target']}` (`sha256:{summary['manuscript_sha']}`, {len(summary['files'])} files)",
        f"- Model: `{summary['model']}` · Round: `{stop['round_number']}` · Generated: `{summary['created_at']}`",
        f"- Status: `ready_to_freeze={str(stop['ready_to_freeze']).lower()}` (`{stop['action']}`) — {stop['reason']}",
        *([f"- Round Note: {stop['round_advisory']}"] if stop.get("round_advisory") else []),
        "", "## Scoreboard (1-6 Scale)", "", "| Reviewer | Score | Decision | Confidence | Claim Alignment | Takeaway |", "|---|---:|---|---:|---|---|",
    ]
    for r in summary["reviews"]:
        if not r.get("ok"):
            lines.append(f"| {r['persona']} | — | ERROR | — | — | {str(r.get('error', 'failed')).replace('|', '/')} |")
        else:
            conf = f"{r['confidence_5']}/5" if r.get("confidence_5") is not None else "—"
            note = (r.get("why_this_score") or r.get("plain_essence") or "").replace("|", "/")[:160]
            lines.append(f"| {r['persona']} | {r['score_6']}/6 | {r['decision']} | {conf} | {r['claim_alignment']} | {note} |")

    for r in (x for x in summary["reviews"] if x.get("ok")):
        lines.extend(["", f"## Review Details (`{r['persona']}`)", ""])
        for label, val in (
            ("Plain Essence", r.get("plain_essence")), ("Core Contributions", "; ".join(r.get("core_contributions") or [])),
            ("Clutter / Distractions to Trim", "; ".join(r.get("clutter_or_distractions") or [])),
            (f"Why {r['score_6']}/6 ({r['decision']})", r.get("why_this_score")),
        ):
            if val:
                lines.append(f"- **{label}**: {val}")
        if r.get("undersold_points"):
            lines.extend(["- **Undersold Points (`Evidence > Claim`)**:", *(f"  - {pt}" for pt in r["undersold_points"])])
        lines.append(f"- **Blockers (`{len(r.get('blockers') or [])}`)**:")
        lines.extend(
            [f"  {i}. **[{b['severity'].upper()} · {b['kind']}]** (`{b['location']}`) {b['issue']}" + (f" → Fix: {b['minimal_fix']}" if b.get("minimal_fix") else "")
             for i, b in enumerate(r["blockers"], 1)] or ["  - None."]
        )
        lines.extend(f"- **{lbl}**: {r[k]}" for lbl, k in (("Top Focus Edit", "top_focus_edit"), ("One Lever for +1", "one_lever_for_plus_one")) if r.get(k))

    if isinstance((cf := summary.get("cross_family_comparison")), dict) and cf.get("enabled"):
        lins, p_i, c_i, fmt_s = cf.get("lineages") or {}, cf["primary"], cf["cross_family"], (lambda v: f"{v}/6" if v is not None else "—")
        d6 = f"{cf['score_delta_6']:+g}" if cf.get("score_delta_6") is not None else "—"
        lines.extend([
            "", "## Cross-Family Comparison", "",
            f"- Lineage Pair: `{lins.get('primary') or 'unknown'}` (`{cf['primary_model']}`) vs. `{lins.get('cross_family') or 'unknown'}` (`{cf['cross_model']}`) · Independent: `{cf['lineage_independent']}`",
            f"- Consensus Score: `{fmt_s(cf.get('consensus_score_6'))}` · Delta (`secondary - primary`): `{d6}`",
            *([f"- **Lineage Warning**: {cf['warning']}"] if cf.get("warning") else []),
            *([f"- **Secondary Review Error**: `{c_i.get('error') or 'failed'}`"] if not cf.get("ok") else []),
            "", "| Slot | Model | Lineage | Score | Decision | Claim Alignment |", "|---|---|---|---:|---|---|",
            f"| Primary | `{cf['primary_model']}` | `{lins.get('primary') or 'unknown'}` | {fmt_s(p_i.get('score_6'))} | {p_i.get('decision') or '—'} | {p_i.get('claim_alignment') or '—'} |",
            f"| Cross-Family | `{cf['cross_model']}` | `{lins.get('cross_family') or 'unknown'}` | {fmt_s(c_i.get('score_6'))} | {c_i.get('decision') or '—'} | {c_i.get('claim_alignment') or '—'} |",
            "", f"- **Shared Blockers (`{len(cf['shared_blockers'])}`)**:",
            *([f"  - `[{b['severity'].upper()} · {b['kind']}]` (`{b['location']}`) {b['issue']}" for b in cf["shared_blockers"]] or ["  - None."]),
            f"- **Divergences (`{len(cf['divergences'])}`)**:", *([f"  - {d}" for d in cf["divergences"]] or ["  - None."]),
        ])

    if isinstance((ratchet := summary.get("score_ratchet")), dict):
        st = ratchet["status"]
        detail = (f"PASS: `{ratchet['current_scores']}` vs prior `{ratchet['prior_scores']}` (deltas: `{ratchet['deltas']}`)." if st == "PASS"
                  else (f"INCOMPLETE: missing current score for `{', '.join(ratchet['missing'])}`." if st == "INCOMPLETE"
                        else f"REGRESSION: {', '.join(ratchet.get('regressions') or [ratchet.get('error', 'failed')])}."))
        lines.extend(["", "## Score Delta vs Prior Panel (1-6 Scale)", "", f"- {detail}"])
    return "\n".join(lines) + "\n"


def run_panel(args: argparse.Namespace, *, runner=subprocess.run) -> int:
    raw_personas = args.personas if args.personas is not None else ",".join(DEFAULT_PERSONAS)
    personas = [p.strip().lower() for p in raw_personas.split(",") if p.strip()]
    if not personas or (bad := [p for p in personas if p not in PERSONAS]):
        raise ValueError(f"invalid --personas: {bad if personas else raw_personas} (expected subset of {list(PERSONAS)})")

    if getattr(args, "blank_bundle", False):
        info = prepare_blank_bundle(
            args.target,
            out_dir=args.out_dir,
            pdf_path=getattr(args, "pdf", None),
            dpi=int(getattr(args, "dpi", 180)),
        )
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    if args.out_dir is None:
        raise ValueError("--out-dir is required unless --blank-bundle is set")

    effort = args.effort or rds_profile.active_gpt_boost().get("effort", "high")
    target = args.target.expanduser().resolve(strict=True)
    repo = args.repo.expanduser().resolve(strict=True) if args.repo else (target.parent if target.is_file() else target)
    manuscript, files, sha = collect_manuscript(
        target,
        max_chars=args.max_chars,
        strip_comments=bool(getattr(args, "strip_comments", False)),
    )
    resolved_model = rds_profile.role_model(args.model, skill="paper-write")
    cross_family = bool(args.cross_family)
    cross_model = _resolve_cross_family_model(args.cross_model) if cross_family else None
    l1, l2, lineage_indep, lineage_warn = _check_cross_family_lineage(resolved_model, cross_model or "") if cross_family else ("", "", False, None)

    out_dir, prior_path, prior_data = args.out_dir.expanduser().resolve(), None, None
    if not args.no_ratchet:
        if args.prior_panel is not None:
            prior_path = args.prior_panel.expanduser().resolve()
            prior_data = _validate_prior_panel(prior_path)
        elif (sibs := _sibling_panels(out_dir, target=target, venue=args.venue, model=resolved_model)):
            prior_path, prior_data = sibs[-1][2], _validate_prior_panel(sibs[-1][2])

    spine = "" if getattr(args, "no_story_spine", False) else _discover_story_spine(target, repo)
    prompts = {p: build_prompt(p, manuscript, venue=args.venue, sha=sha, focus=args.focus, story_spine=spine) for p in personas}
    cross_prompt = (prompts.get("calibrated") or build_prompt("calibrated", manuscript, venue=args.venue, sha=sha, focus=args.focus, story_spine=spine)) if cross_family else ""

    if cross_family and lineage_warn:
        print(lineage_warn, file=sys.stderr)
    if args.dry_run:
        print(json.dumps({
            "target": str(target), "repo": str(repo), "files": files, "manuscript_sha": sha, "model": resolved_model,
            "venue": args.venue, "personas": personas, "effort": effort, "cross_family": cross_family, "cross_model": cross_model,
            "lineages": {"primary": l1, "cross_family": l2} if cross_family else None,
            "lineage_independent": lineage_indep if cross_family else None, "lineage_warning": lineage_warn if cross_family else None,
            "llm_calls_planned": len(personas) + int(cross_family), "out_dir": str(out_dir),
            "prior_panel": str(prior_path) if prior_path else None,
            "prompt_chars": {**{k: len(v) for k, v in prompts.items()}, **({"cross_family": len(cross_prompt)} if cross_family else {})},
        }, ensure_ascii=False, indent=2))
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    for p, txt in {**prompts, **({"cross_family": cross_prompt} if cross_family else {})}.items():
        (out_dir / f"prompt_{p}.md").write_text(txt, encoding="utf-8")

    with ThreadPoolExecutor(max_workers=min(4, len(personas) + int(cross_family))) as pool:
        futs = [pool.submit(_run_review, p, prompts[p], repo=repo, model=resolved_model, effort=effort,
                            out_file=out_dir / f"review_{p}.json", timeout=args.timeout, runner=runner, manuscript_sha=sha) for p in personas]
        cf_fut = (pool.submit(_run_review, "calibrated", cross_prompt, repo=repo, model=cross_model or "", effort=effort,
                              out_file=out_dir / "review_cross_family.json", timeout=args.timeout, runner=runner,
                              manuscript_sha=sha, family_slot="cross_family") if cross_family else None)
        reviews = [f.result() for f in futs]
        cross_review = cf_fut.result() if cf_fut is not None else None

    ok_all = all(r.get("ok") for r in reviews) and (cross_review is None or bool(cross_review.get("ok")))
    stop = _compute_stop_signal(reviews, cross_review, ok_all=ok_all, prior_rounds=len(_sibling_panels(out_dir, target=target, venue=args.venue)))
    by_p = {r.get("persona"): r for r in reviews if r.get("ok")}
    primary_rev = next((by_p[n] for n in ("calibrated", "fair", "friendly", "hostile") if n in by_p), reviews[0] if reviews else None)
    cf_comp = (_compare_cross_family(primary_rev, cross_review, primary_model=resolved_model, cross_model=cross_model or "",
                                     l1=l1, l2=l2, lineage_independent=lineage_indep, lineage_warning=lineage_warn)
               if cross_family and cross_review is not None else None)
    summary = {
        "target": str(target), "files": files, "manuscript_sha": sha, "venue": args.venue, "model": resolved_model,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stop_signal": stop, "reviews": reviews, "cross_family_comparison": cf_comp, "score_ratchet": None,
    }
    summary_json, summary_md = out_dir / "panel_summary.json", out_dir / "panel_summary.md"

    def _save() -> None:
        summary_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        summary_md.write_text(render_summary_md(summary), encoding="utf-8")

    _save()
    ratchet: dict | None = None
    if prior_path is not None:
        try:
            ratchet = _evaluate_score_ratchet(reviews, prior_path, prior_data=prior_data)
        except Exception as exc:
            ratchet = {"prior_file": str(prior_path), "prior_scores": {}, "current_scores": {}, "deltas": {},
                       "regressions": [], "missing": [], "status": "ERROR", "error": str(exc), "ok": False}
        summary["score_ratchet"] = ratchet
        _save()

    print(f"PANEL {'OK' if ok_all else 'PARTIAL'} sha={sha} ready_to_freeze={stop['ready_to_freeze']} action={stop['action']} summary={summary_md}")
    for r in reviews:
        print(f"  {r['persona']:10s} {r['score_6']}/6  {r['decision']}  align={r['claim_alignment']}" if r.get("ok") else f"  {r['persona']:10s} ERROR: {r.get('error', '?')}")
    if cross_review is not None:
        print(f"  cross      {cross_review['score_6']}/6  {cross_review['decision']}  ({cross_model})" if cross_review.get("ok") else f"  cross      ERROR: {cross_review.get('error', '?')}  ({cross_model})")

    strict = bool(args.strict_ratchet) and not bool(args.allow_regression)
    if ratchet and ratchet.get("regressions"):
        msg = "SCORE RATCHET NOTE: " + ", ".join(ratchet["regressions"])
        if strict:
            print(msg.replace("NOTE:", "FAILED:"), file=sys.stderr)
            return 2
        print(f"  {msg} (advisory; pass --strict-ratchet to enforce)")
    if ratchet and ratchet.get("status") in ("INCOMPLETE", "ERROR") and strict:
        print(f"SCORE RATCHET {ratchet['status']}: {', '.join(ratchet.get('missing') or []) or ratchet.get('error') or ratchet['status']}", file=sys.stderr)
        return 1
    return 0 if ok_all else 1


def main(argv: list[str] | None = None, *, runner=subprocess.run) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", type=Path, help="Compiled manuscript .pdf, paper directory, or .tex/.md file")
    ap.add_argument("--out-dir", type=Path, default=None, help="output directory (optional when --blank-bundle is set)")
    ap.add_argument("--blank-bundle", action="store_true", help="materialize isolated comment-stripped paper + 180-DPI page PNGs and exit")
    ap.add_argument("--pdf", type=Path, default=None, help="explicit PDF path rendered into pages/ under --blank-bundle")
    ap.add_argument("--dpi", type=int, default=180, help="PNG resolution for --blank-bundle page renders")
    ap.add_argument("--strip-comments", action="store_true", help="strip unescaped LaTeX %% comments before sending manuscript")
    ap.add_argument("--no-story-spine", action="store_true", help="omit NOTEBOOK.md author context for pure cold-read review")
    ap.add_argument("--repo", type=Path, default=None, help="working repository passed to read-only reviewer")
    ap.add_argument("--venue", default="ICML", help="target venue name (e.g. ICML, NeurIPS, ICLR)")
    ap.add_argument("--model", default="independent-reviewer")
    ap.add_argument("--personas", default=None, help="comma-separated subset of calibrated,fair,hostile,friendly (default: calibrated — 1 LLM call)")
    ap.add_argument("--cross-family", action="store_true", help="opt-in dual-family blind review on a secondary lineage")
    ap.add_argument("--cross-model", default="cross-family-reviewer", help="secondary reviewer role/model for --cross-family")
    ap.add_argument("--effort", default=None)
    ap.add_argument("--focus", default="", help="optional specific question to check alongside full review")
    ap.add_argument("--prior-panel", type=Path, default=None, help="prior panel_summary.json for native 1-6 score delta check")
    ap.add_argument("--no-ratchet", action="store_true", help="skip automatic score comparison against prior panels")
    ap.add_argument("--strict-ratchet", action="store_true", help="return exit code 2 on score_6 drop (default is advisory)")
    ap.add_argument("--allow-regression", action="store_true", help="do not return exit code 2 even under --strict-ratchet")
    ap.add_argument("--max-chars", type=int, default=MAX_BUNDLE_CHARS)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    try:
        return run_panel(args, runner=runner)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"review_panel: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
