"""Clinical blind-review rubric constants, 3-stage blind reconstruction prompts & venue calibration (0 LLM tokens).

Pure-constant helper module imported by `review_triage_lib.py` and `review_panel.py`.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any

EVIDENCE_PLACEMENT_CONSTITUTION = (
    "Evidence placement & voice constitution: Every claim must be supported; every number must earn its place in the prose. "
    "Require a clean 4-beat Abstract (Problem -> Causal Motivation explaining why prior work fails -> Top-Level Mechanism -> Compact Results <=25-30% of words, 0-3 numbers). "
    "Do NOT penalize an Abstract for having 0-2 empirical numbers when Tables/Results carry full measurements, and do NOT force Conclusion to replay Abstract numbers. "
    "Penalize result-ledger or mini-rebuttal abstracts (dumping ablation controls, paired-interval caveats, seed/recipe disclaimers, or GPU/kernel specs into the Abstract), "
    "prose reciting table rows cell-by-cell, premature Page-1 caveats, performative blog/lecture register "
    "('Let us pause', 'Here is the catch', 'You might think... But', staged Q&A), and unsupported simplifications that hide reversals or drop scope bounds from the manuscript. "
    "Route each fix to its proper `destination` (`abstract|introduction|method|setup|results|table|limitations|conclusion|appendix|track1_method`) rather than piling qualifiers onto Page 1.\n"
)

COMPARE_EVIDENCE_PRESERVATION = (
    "Evidence-placement tie-break: When verified claims, scope bounds, and negative results are preserved equally across the full manuscript, prefer the draft with clearer 4-beat Abstract flow, "
    "cleaner evidence placement (fewer redundant table recitations or Page-1 scorecards/rebuttal clutter), and restrained academic voice over denser numbers, defensive hedging, or blog-style prose. "
    "Relocating secondary ablations, paired-interval caveats, seed/recipe qualifiers, or low-level kernel specs OUT of the Abstract into Experiments/Tables/Limitations is proper layering—NEVER flag it as `soundness_regression_in`. "
    "Flag `soundness_regression_in` ONLY when a shorter draft drops a real failure regime, baseline win, cross-zero CI, or required precondition from the manuscript as a whole.\n"
)

EXPOSITION_ISSUES = frozenset({
    "SCORECARD_ABSTRACT",
    "ABSTRACT_MISSING_MOTIVATION",
    "ABSTRACT_REBUTTAL_BLOAT",
    "TABLE_RECITATION",
    "INSIDER_OPENING",
    "PREMATURE_CAVEAT",
    "IMPLEMENTATION_FIRST",
    "CONCLUSION_REPLAY",
    "BLOG_REGISTER",
    "UNSUPPORTED_SIMPLIFICATION",
    "SHALLOW_SURFACE_PATCH",
})

BLIND_READ_PROMPTS: tuple[str, str, str] = (
    (
        "Stage A (First-Read Reconstruction): Read ONLY the title, abstract, and supplied opening figure.\n"
        "Reconstruct the 4 Abstract beats in your own words: (1) Problem, (2) Causal Motivation (why existing approaches fail), "
        "(3) Proposed Method (top-level operation), and (4) Principal Claim & Compact Outcome.\n"
        "Identify the stated conditions, quote the shortest supporting passage per beat, mark missing/weak beats unknown, flag if results or ablation chatter overwhelm motivation, and do NOT propose revisions.\n"
        "Using only the manuscript text assigned to this stage, recover the open question, key observation, intellectual advance, and established consequence in your own words. "
        "State the strongest claim the text itself warrants. Mark anything unrecoverable as unclear. Do not infer author intent or supply a missing contribution. Preserve the existing response format."
    ),
    (
        "Stage B (Independent Prediction): Read the introduction, method, and evaluation design (before results).\n"
        "Reconstruct the operation, assumptions, expected consequence, closest competing explanation, and the discriminating comparison that would weaken the account.\n"
        "Record any outcome already disclosed in the supplied material; do NOT invent missing results.\n"
        "Using only the manuscript text assigned to this stage, trace the central argument from premise or observation through inference to claim. "
        "Identify the earliest materially missing step, if any, and give its section and the strongest weaker conclusion a reader can recover without supplying that step. "
        "If the step is recoverable elsewhere, cite it. Do not invent an intended argument. Preserve the existing response format."
    ),
    (
        "Stage C (Evidence Audit vs Frozen Reconstructions): Read the full manuscript alongside the frozen Stage A/B reconstructions.\n"
        "Trace each principal claim to supporting evidence, compare predicted discriminating tests against actual controls, "
        "and flag scope shifts, unsupported attribution (`motivates` written as `supports`), or gaps between intended and recovered arguments.\n"
        "Compare the blind recoveries with the manuscript's explicit claims and supporting evidence. "
        "If a missing inference materially weakens recovery of the central contribution and meets the existing major-issue threshold, emit at most ONE item in major_issues.\n"
        "Use the existing fields:\n"
        "location = explicit section name and subsection, if known\n"
        "issue = \"[missing_inference] Missing step: ... Blind recovery: ...\"\n"
        "fix = the smallest evidence-supported inference to state, or the evidence needed, or the claim to narrow.\n"
        "Do not diagnose a gap solely because wording is vague, a claim is buried, or blind readers disagree. "
        "Do not promote an unsupported author intention into a finding. If no qualifying gap exists, emit no such item. Preserve all other review criteria and output fields."
    ),
)

REVIEW_RUBRIC = (
    "Five-dimension clinical anchors (1-6 independently; mark NA if required material is inaccessible; never average away a contradiction or missing decisive control):\n"
    "- QUESTION & STRUCTURAL TENSION: 1 absent | 2 topic only | 3 gap asserted | 4 gap grounded in prior evidence | 5 competing expectations identified | 6 decisive distinction & scope recoverable.\n"
    "- MECHANISM & FIDELITY: 1 contradictory | 2 operation unspecified | 3 incomplete | 4 computation reproducible | 5 assumptions/consequences traceable | 6 derivation, implementation & mechanism agree.\n"
    "- NOVELTY & POSITIONING: 1 prior work misrepresented | 2 difference unspecified | 3 asserted | 4 closest prior identified | 5 operational difference established | 6 distinct contribution supported fairly.\n"
    "- EVIDENCE & VALIDITY: 1 claim contradicted | 2 decisive evidence absent | 3 partial support | 4 main comparison interpretable | 5 key alternatives & uncertainty addressed | 6 internal & external validity established.\n"
    "- EXPOSITION & RECONSTRUCTION: 1 claim unrecoverable | 2 major ambiguity | 3 heavy inference needed | 4 main argument recoverable | 5 evidence & figure roles clear | 6 independent reconstructions agree on claim, mechanism & limits.\n"
    "Anti-Goodhart & Human-Eye Uncanny guard: Do NOT reward emotional intensity, benchmark count, or rhetorical novelty; distinguish legitimate research questions from staged blog dialogue; "
    "do NOT penalize restrained prose, first-person clarity, or candid negative findings. Flag drafts that pass lexical wordlists yet keep an LLM template skeleton "
    "(trailing `, demonstrating/highlighting/underscoring that...` commentary, metronome antithesis chains, abstract-noun subjects) or flatten a domain-native 3D/spatial Figure 1 into a generic 2D textbook dashboard.\n"
)

REVIEW_ROUTING = (
    "Issue routing & method-paper co-evolution: Route each issue to the smallest effective fix (`method` | `novelty` | `exposition` | `code-audit` | `research`). "
    "If writing cannot be stated cleanly because the method relies on ad-hoc switches, A+B+C patchwork, or unresolved cross-environment reversals, "
    "escalate (`rollback_to_tier1` / `rollback_to_tier2`) and propose the cheapest discriminating probe instead of patching prose.\n"
)

_VENUE_PROFILES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("acl", "emnlp", "naacl", "eacl", "tacl", "arr"),
     "Venue tradition (Language Research / ACL ARR): prioritize linguistic/computational question clarity, data provenance, construct validity, concrete error analysis, and a clean dedicated Limitations section (no figures/tables inside Limitations)."),
    (("cvpr", "iccv", "eccv", "tpami", "ijcv"),
     "Venue tradition (Computer Vision): prioritize observable failure clarity, matched-budget visual/quantitative comparisons, figure readability, and explicit visual failure cases."),
    (("mlsys", "osdi", "sosp", "asplos", "nsdi", "systems"),
     "Venue tradition (Systems & Efficiency): prioritize real workload bottlenecks, matched implementation baselines, end-to-end wall-clock/memory accounting, and regimes where speedup disappears."),
    (("nature", "science", "nmi"),
     "Venue tradition (General Science / Archival): prioritize broad scientific significance independent of model naming, multiple converging lines of evidence, rival explanations, and explicit scope boundaries."),
    (("jmlr",),
     "Venue tradition (Archival ML / JMLR): prioritize complete formal definitions, tight proof conditions, counterexamples, and thorough systematic empirical boundaries."),
)


def venue_tradition_clause(venue: str) -> str:
    """Return a 1-line clinical calibration cue for the target venue family."""
    v = (venue or "ICML").strip().lower()
    for keys, msg in _VENUE_PROFILES:
        if any(k in v for k in keys):
            return msg + "\n"
    return (
        "Venue tradition (General ML / ICML-NeurIPS-ICLR): prioritize the unresolved learning discrepancy, "
        "discriminating controls against the closest competing explanation, assumptions, and generalization boundaries.\n"
    )


_STAGE_A_SPLIT_RE = re.compile(
    r"(?:\\section\*?(?:\[[^\]]*\])?\{|^\s*#{1,3}\s+(?:\d+\.?\s+)?(?:Introduction|Background|Related\s+Work|Preliminaries|Method|Approach|Experiments?|Results?|引言|方法|实验)\b|^\s*(?:1\.?\s+)?(?:Introduction|Background|Related\s+Work|Method|Approach|Experiments?|Results?)\s*$)",
    re.I | re.M,
)
_STAGE_B_SPLIT_RE = re.compile(
    r"(?:\\(?:sub){0,2}section\*?\s*(?:\[[^\]]*\])?\s*\{[^}\n]*(?:experiments?|results?|main\s+results?|evaluation|empirical|ablation|benchmark|实验|结果)[^}\n]*\}"
    r"|^\s*#{1,4}\s+[^\n]*(?:experiments?|results?|main\s+results?|evaluation|empirical|ablation|benchmark|实验|结果)"
    r"|^\s*(?:\d+(?:\.\d+)*\.?\s+)?(?:Main\s+Results?|Experiments?|Results?|Empirical\s+Evaluation|Evaluation)\s*$)",
    re.I | re.M,
)


def build_blind_reconstruction_prompts(text: str, *, venue: str = "ICML") -> dict[str, Any]:
    """Slice isolated Stage A (title/abstract/fig1), Stage B (before results), and Stage C (full); mark `not_blind` if boundaries cannot isolate results."""
    m_a = _STAGE_A_SPLIT_RE.search(text)
    stage_a_isolated = bool(m_a is not None and m_a.start() > 0)
    stage_a_txt = text[: m_a.start()].strip()[:6000] if stage_a_isolated else ""

    m_b = _STAGE_B_SPLIT_RE.search(text)
    stage_b_isolated = bool(m_b is not None and m_b.start() > 0)
    stage_b_txt = text[: m_b.start()].strip()[:18000] if stage_b_isolated else ""

    v_line = venue_tradition_clause(venue)
    blind_status = "isolated" if (stage_a_isolated and stage_b_isolated) else "not_blind"
    return {
        "stage_a": f"{v_line}{BLIND_READ_PROMPTS[0]}\n\n--- EXCERPT A ---\n{stage_a_txt}\n--- END ---" if stage_a_isolated else "",
        "stage_b": f"{v_line}{BLIND_READ_PROMPTS[1]}\n\n--- EXCERPT B ---\n{stage_b_txt}\n--- END ---" if stage_b_isolated else "",
        "stage_c": f"{v_line}{BLIND_READ_PROMPTS[2]}\n{REVIEW_RUBRIC}\n--- FULL MANUSCRIPT ---\n{text[:90000]}\n--- END ---",
        "stage_a_isolated": stage_a_isolated,
        "stage_b_isolated": stage_b_isolated,
        "blind_status": blind_status,
    }


def run_blind_reconstruction(
    text: str, *, venue: str, iso_dir: Path, out_dir: Path, model: str, effort: str, timeout: int, call_fn, runner=None
) -> dict[str, Any]:
    """Execute isolated Stage A & B blind reconstructions in an empty scratch cwd (zero manuscript files on disk)."""
    st = build_blind_reconstruction_prompts(text, venue=venue)
    if st["blind_status"] != "isolated":
        return {"blind_status": "not_blind", "stage_a_isolated": st["stage_a_isolated"], "stage_b_isolated": st["stage_b_isolated"], "stage_a": "", "stage_b": "", "focus_addon": ""}
    with tempfile.TemporaryDirectory(prefix="rds_blind_empty_") as blind_cwd:
        empty_dir = Path(blind_cwd)
        ok_a, raw_a, _ = call_fn(st["stage_a"], cwd=empty_dir, model=model, effort=effort, out_file=out_dir / "stage_a_recon.txt", timeout=timeout, runner=runner)
        ok_b, raw_b, _ = call_fn(st["stage_b"], cwd=empty_dir, model=model, effort=effort, out_file=out_dir / "stage_b_recon.txt", timeout=timeout, runner=runner)
    if not (ok_a and ok_b):
        return {"blind_status": "not_blind", "stage_a_isolated": ok_a, "stage_b_isolated": ok_b, "stage_a": raw_a[:1500] if ok_a else "", "stage_b": raw_b[:1500] if ok_b else "", "focus_addon": ""}
    addon = f"\nFrozen Stage A/B independent blind reconstructions:\n[Stage A]\n{raw_a[:1500]}\n[Stage B]\n{raw_b[:1500]}\n"
    return {"blind_status": "isolated", "stage_a_isolated": True, "stage_b_isolated": True, "stage_a": raw_a[:1500], "stage_b": raw_b[:1500], "focus_addon": addon}


_BUNDLE_SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{30,}|Bearer\s+[A-Za-z0-9._-]{24,})\b"
)
_BUNDLE_HOME_RE = re.compile(
    r"(?:[A-Za-z]:[/\\]{1,4}U" + r"sers[/\\]{1,4}[^/\s\\\"']+|/U" + r"sers/[A-Za-z0-9._-]+/|/ho" + r"me/[A-Za-z0-9._-]+/)"
)


def scrub_bundle_bytes(raw: bytes) -> tuple[bytes, int]:
    """Redact API tokens and local user-home paths from UTF-8 text before staging into an isolated audit bundle."""
    try:
        txt = raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw, 0
    hits = 0
    txt, n1 = _BUNDLE_SECRET_RE.subn("<REDACTED_SECRET>", txt)
    txt, n2 = _BUNDLE_HOME_RE.subn("<REDACTED_HOME>/", txt)
    hits = n1 + n2
    return (txt.encode("utf-8"), hits) if hits else (raw, 0)


def stage_code_files(
    code_paths: list[Path],
    code_root: Path,
    *,
    skip_dirs: frozenset[str],
    exts: frozenset[str],
    max_bytes: int,
) -> dict[str, Any]:
    """Copy code files into an isolated bundle with collision-free paths, symlink containment, and secret scrubbing."""
    import hashlib

    hasher = hashlib.sha256()
    copied: list[str] = []
    seen_dest: set[str] = set()
    skipped_too_big: list[dict[str, Any]] = []
    skipped_outside: list[str] = []
    missing_paths: list[str] = []
    redacted_files: list[str] = []

    def _unique_rel(cand: str, parent_hint: str) -> str:
        if cand not in seen_dest:
            return cand
        p = Path(cand)
        hinted = (Path(f"{parent_hint}__{p.parts[0]}") / Path(*p.parts[1:])).as_posix() if parent_hint else cand
        if hinted not in seen_dest:
            return hinted
        idx = 2
        while True:
            alt = f"{p.parent.as_posix()}/{p.stem}__{idx}{p.suffix}".lstrip("./") if str(p.parent) != "." else f"{p.stem}__{idx}{p.suffix}"
            if alt not in seen_dest:
                return alt
            idx += 1

    def _emit_file(sp_file: Path, dest_rel: str, parent_hint: str) -> None:
        sz = sp_file.stat().st_size
        if sz > max_bytes:
            skipped_too_big.append({"path": dest_rel, "size_mb": round(sz / 1048576.0, 2)})
            return
        safe_rel = _unique_rel(dest_rel, parent_hint)
        seen_dest.add(safe_rel)
        raw, red_n = scrub_bundle_bytes(sp_file.read_bytes())
        if red_n:
            redacted_files.append(safe_rel)
        dst = code_root / safe_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
        hasher.update(safe_rel.encode("utf-8") + b"\0" + raw)
        copied.append(safe_rel)

    for src in code_paths:
        sp = src.expanduser().resolve()
        if not sp.exists():
            missing_paths.append(str(src))
            continue
        if sp.is_file():
            _emit_file(sp, sp.name, sp.parent.name)
            continue
        root_label = _unique_rel(sp.name, sp.parent.name) if any(c.startswith(sp.name + "/") for c in seen_dest) else sp.name
        for p in sorted(sp.rglob("*")):
            if not p.is_file():
                continue
            try:
                resolved = p.resolve()
                if not resolved.is_relative_to(sp):
                    skipped_outside.append(str(p))
                    continue
            except OSError:
                skipped_outside.append(str(p))
                continue
            rel = p.relative_to(sp)
            if any(part in skip_dirs or part.startswith(".git") for part in rel.parts[:-1]):
                continue
            if p.suffix.lower() not in exts:
                continue
            _emit_file(resolved, (Path(root_label) / rel).as_posix(), sp.parent.name)

    return {
        "code_sha256": hasher.hexdigest()[:16],
        "copied": copied,
        "missing_paths": missing_paths,
        "skipped_too_big": skipped_too_big,
        "skipped_outside": skipped_outside,
        "redacted_files": redacted_files,
    }
