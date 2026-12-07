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
import hashlib, json, os, random, re, shutil, subprocess, sys, tempfile
from pathlib import Path

sys.dont_write_bytecode = True
_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)
ROOT_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(ROOT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(ROOT_SCRIPTS))
import rds_profile  # noqa: E402
from latex_text import strip_tex_comments as _strip_tex_comments_raw  # noqa: E402
from review_panel_prompts import (  # noqa: E402
    PERSONAS,
    build_compare_prompt,
    build_pitch_prompt,
    build_prompt,
    build_triage,
    extract_pitch_excerpt,
    render_compare_md,
    render_pitch_md,
    render_summary_md,
)

SCORE6_DECISION = {6: "Strong Accept", 5: "Accept", 4: "Weak Accept", 3: "Weak Reject", 2: "Reject", 1: "Strong Reject"}
CLAIM_ALIGNMENTS = ("matched", "overclaimed", "undersold")
BLOCKER_KINDS = ("factual_defect", "missing_evidence", "clarity")
SEVERITIES = ("fatal", "major", "minor")
MAX_BUNDLE_CHARS, DEFAULT_PERSONAS = 90000, ("calibrated",)

_TEX_INPUT_RE = re.compile(r"(?<!\\)(?:\\\\)*%[^\n]*|\\(?:input|include)\{([^}]+)\}")
_TABLE_OR_THM_RE = re.compile(r"\\begin\{(?:table\*?|tabular\*?|threeparttable|proposition|theorem|lemma)\}[\s\S]{0,6000}?\\end\{(?:table\*?|tabular\*?|threeparttable|proposition|theorem|lemma)\}", re.I)
_WORD_RE = re.compile(r"[a-z0-9]{3,}|[\u4e00-\u9fff]{2,}", re.I)
_STOP = frozenset({"the", "and", "for", "that", "with", "this", "from", "are", "was", "were", "have", "has", "not", "into", "over"})
_SEV_RANK = {"fatal": 0, "major": 1, "minor": 2}
_KIND_RANK = {"factual_defect": 0, "missing_evidence": 1, "clarity": 2}


def strip_tex_comments(text: str) -> str:
    """Strip unescaped LaTeX `%` comments while preserving `\\%` and paragraph blank lines."""
    out: list[str] = []
    for raw_line, clean_line in zip(text.splitlines(), _strip_tex_comments_raw(text).splitlines()):
        if not raw_line.strip():
            out.append("")
            continue
        cleaned = clean_line.rstrip()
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
    return next((o for o in reversed(found) if any(k in o for k in ("score_6", "decision", "blockers", "plain_essence", "persona", "preferred", "ready_to_draft"))), found[-1] if found else None)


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


def _exec_json_call(
    prompt: str, *, repo: Path, model: str, effort: str, out_file: Path, timeout: int, runner,
) -> tuple[dict | None, str | None]:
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
        return None, f"{type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        return None, (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:400]
    raw = out_file.read_text(encoding="utf-8-sig", errors="replace") if out_file.is_file() else (proc.stdout or "")
    parsed = extract_json_payload(raw)
    if parsed is None:
        return None, f"reviewer did not return parseable JSON ({raw[:200]})"
    return parsed, None


def _run_pitch_mode(args: argparse.Namespace, *, target: Path, repo: Path, model: str, effort: str, runner) -> int:
    manuscript, files, sha = collect_manuscript(target, max_chars=args.max_chars, strip_comments=True)
    excerpt = extract_pitch_excerpt(manuscript)
    img_raw = getattr(args, "image", None)
    img_path = str(img_raw.expanduser().resolve(strict=True)) if img_raw else ""
    prompt = build_pitch_prompt(excerpt, venue=args.venue, sha=sha, focus=args.focus, image_path=img_path)
    out_dir = args.out_dir.expanduser().resolve()
    if args.dry_run:
        print(json.dumps({
            "mode": "pitch", "target": str(target), "files": files, "manuscript_sha": sha, "model": model,
            "venue": args.venue, "effort": effort, "image": img_path or None, "llm_calls_planned": 1,
            "excerpt_chars": len(excerpt), "prompt_chars": len(prompt), "out_dir": str(out_dir),
        }, ensure_ascii=False, indent=2))
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "prompt_pitch.md").write_text(prompt, encoding="utf-8")
    out_file = out_dir / "review_pitch.json"
    parsed, err = _exec_json_call(prompt, repo=repo, model=model, effort=effort, out_file=out_file, timeout=args.timeout, runner=runner)
    if err or not isinstance(parsed, dict) or not str(parsed.get("plain_essence") or "").strip():
        print(f"PITCH ERROR: {err or 'incomplete pitch JSON'}", file=sys.stderr)
        return 1
    pitch = {
        "mode": "pitch", "venue": args.venue, "manuscript_sha": sha,
        "plain_essence": str(parsed.get("plain_essence") or "").strip(),
        "core_bet": str(parsed.get("core_bet") or "").strip(),
        "exhibit_gaps": _as_str_list(parsed.get("exhibit_gaps")),
        "packaging_risk": str(parsed.get("packaging_risk") or "none").strip().lower(),
        "ready_to_draft": bool(parsed.get("ready_to_draft", False)),
        "top_fix_before_drafting": str(parsed.get("top_fix_before_drafting") or "").strip(),
    }
    summary = {
        "mode": "pitch", "target": str(target), "files": files, "manuscript_sha": sha, "venue": args.venue,
        "model": model, "image": img_path or None,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "pitch": pitch,
    }
    out_file.write_text(json.dumps(pitch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "pitch_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_p = out_dir / "pitch_summary.md"
    md_p.write_text(render_pitch_md(summary), encoding="utf-8")
    print(f"PITCH OK sha={sha} ready_to_draft={pitch['ready_to_draft']} packaging={pitch['packaging_risk']} gaps={len(pitch['exhibit_gaps'])} summary={md_p}")
    return 0


def _run_compare_mode(args: argparse.Namespace, *, target: Path, repo: Path, model: str, effort: str, runner) -> int:
    old_target = args.compare.expanduser().resolve(strict=True)
    half_chars = max(12000, int(args.max_chars) // 2)
    new_text, new_files, new_sha = collect_manuscript(target, max_chars=half_chars, strip_comments=True)
    old_text, old_files, old_sha = collect_manuscript(old_target, max_chars=half_chars, strip_comments=True)
    n = max(1, int(getattr(args, "n", 1) or 1))
    rng = random.Random(getattr(args, "seed", None))
    if n == 1:
        orders = [rng.choice(("AB", "BA"))]
    else:
        orders = [("AB" if i % 2 == 0 else "BA") for i in range(n)]
        rng.shuffle(orders)
    out_dir = args.out_dir.expanduser().resolve()
    if args.dry_run:
        print(json.dumps({
            "mode": "compare", "new_target": str(target), "old_target": str(old_target),
            "new_sha": new_sha, "old_sha": old_sha, "new_files": new_files, "old_files": old_files,
            "model": model, "venue": args.venue, "effort": effort, "llm_calls_planned": n,
            "orders": orders, "out_dir": str(out_dir),
        }, ensure_ascii=False, indent=2))
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)

    def _one_judge(idx: int, order: str) -> dict:
        da, db = (new_text, old_text) if order == "AB" else (old_text, new_text)
        prompt = build_compare_prompt(da, db, venue=args.venue, focus=args.focus)
        (out_dir / f"prompt_compare_{idx}.md").write_text(prompt, encoding="utf-8")
        jf = out_dir / f"compare_{idx}.json"
        parsed, err = _exec_json_call(prompt, repo=repo, model=model, effort=effort, out_file=jf, timeout=args.timeout, runner=runner)
        if err or not isinstance(parsed, dict):
            return {"index": idx, "order": order, "ok": False, "error": err or "invalid JSON"}
        raw_pref = str(parsed.get("preferred") or "tie").strip().upper()
        raw_reg = str(parsed.get("soundness_regression") or "none").strip().upper()
        map_slot = (lambda s: "new" if s == ("A" if order == "AB" else "B") else ("old" if s in ("A", "B") else s.lower()))
        pref_mapped = map_slot(raw_pref) if raw_pref in ("A", "B") else "tie"
        reg_mapped = map_slot(raw_reg) if raw_reg in ("A", "B") else "none"
        ess_a, ess_b = str(parsed.get("essence_a") or "").strip(), str(parsed.get("essence_b") or "").strip()
        ess_new, ess_old = (ess_a, ess_b) if order == "AB" else (ess_b, ess_a)
        conf = _parse_score(parsed.get("confidence_5"))
        rec = {
            "index": idx, "order": order, "ok": True, "preferred_raw": raw_pref, "preferred_mapped": pref_mapped,
            "soundness_regression_raw": raw_reg, "soundness_regression_mapped": reg_mapped,
            "confidence_5": int(round(conf)) if (conf is not None and 1.0 <= conf <= 5.0) else None,
            "essence_new": ess_new, "essence_old": ess_old,
            "reasons": _as_str_list(parsed.get("reasons")),
            "human_decision_note": str(parsed.get("human_decision_note") or "").strip(),
        }
        jf.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return rec

    with ThreadPoolExecutor(max_workers=min(3, n)) as pool:
        judges = [f.result() for f in [pool.submit(_one_judge, i + 1, ord_i) for i, ord_i in enumerate(orders)]]

    ok_j = [j for j in judges if j.get("ok")]
    new_wins = sum(j["preferred_mapped"] == "new" for j in ok_j)
    old_wins = sum(j["preferred_mapped"] == "old" for j in ok_j)
    ties = sum(j["preferred_mapped"] == "tie" for j in ok_j)
    new_regs = sum(j["soundness_regression_mapped"] == "new" for j in ok_j)
    if not ok_j:
        rec_act = "error"
    elif new_regs * 2 > len(ok_j) or (len(ok_j) == 1 and new_regs == 1):
        rec_act = "discard_overclaim"
    elif new_wins > old_wins:
        rec_act = "keep_new"
    elif old_wins > new_wins:
        rec_act = "revert_or_revise"
    else:
        rec_act = "human_tiebreak"

    result = {
        "mode": "compare", "venue": args.venue, "model": model,
        "new_target": str(target), "old_target": str(old_target), "new_sha": new_sha, "old_sha": old_sha,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "votes": {"total": len(ok_j), "new_wins": new_wins, "old_wins": old_wins, "ties": ties, "new_soundness_regressions": new_regs},
        "recommended_action": rec_act, "judges": judges,
    }
    (out_dir / "compare_summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_p = out_dir / "compare_summary.md"
    md_p.write_text(render_compare_md(result), encoding="utf-8")
    print(f"COMPARE {'OK' if ok_j else 'ERROR'} votes=new:{new_wins}/old:{old_wins}/tie:{ties} new_regressions={new_regs} action={rec_act} summary={md_p}")
    return 0 if len(ok_j) == n else 1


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
    resolved_model = rds_profile.role_model(args.model, skill="paper-write")
    if getattr(args, "compare", None) is not None:
        return _run_compare_mode(args, target=target, repo=repo, model=resolved_model, effort=effort, runner=runner)
    if getattr(args, "mode", "full") == "pitch":
        return _run_pitch_mode(args, target=target, repo=repo, model=resolved_model, effort=effort, runner=runner)

    manuscript, files, sha = collect_manuscript(
        target,
        max_chars=args.max_chars,
        strip_comments=bool(getattr(args, "strip_comments", False)),
    )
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
    triage = build_triage(reviews, cross_review)
    summary = {
        "target": str(target), "files": files, "manuscript_sha": sha, "venue": args.venue, "model": resolved_model,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "gate1_pitch_skipped": bool(getattr(args, "skip_pitch", False)),
        "stop_signal": stop, "triage": triage, "reviews": reviews, "cross_family_comparison": cf_comp, "score_ratchet": None,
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
    ap.add_argument("--mode", choices=("full", "pitch"), default="full", help="full blind review or Gate-1 pitch cold-read (Title + Abstract + Intro + Fig. 1)")
    ap.add_argument("--image", type=Path, default=None, help="optional Figure 1 PNG/PDF path attached to --mode pitch")
    ap.add_argument("--skip-pitch", action="store_true", help="record explicit bypass of Gate 1 pitch check in Gate 2 review summary")
    ap.add_argument("--compare", type=Path, default=None, metavar="PREV_TARGET", help="Gate-3 random-order pairwise blind comparison against PREV_TARGET (no auto git reset)")
    ap.add_argument("--n", type=int, default=1, help="number of blind pairwise judges under --compare (default: 1; use 3 for stronger noise rejection)")
    ap.add_argument("--seed", type=int, default=None, help="optional RNG seed for deterministic AB/BA order under --compare")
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
