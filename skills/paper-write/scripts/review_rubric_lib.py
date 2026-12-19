"""Clinical blind-review rubric constants & venue calibration (0 LLM tokens).

Pure-constant helper module imported by `review_triage_lib.py` and `review_panel.py`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

THREE_TIER_EVIDENCE_ROUTING = (
    "3-tier evidence routing: Main Prose owns causal claim + 1-2 load-bearing anchors; "
    "Main Table owns clean primary comparison (<=1 metric/cell, no \\resizebox cramming); "
    "Appendix owns full grids, SD/min/CI chains, hardware specs, and secondary ablations.\n"
)

DETERMINISTIC_PRECEDENCE_CONTRACT = (
    "Deterministic-scorecard precedence & non-contradiction: " + THREE_TIER_EVIDENCE_ROUTING
    + "Verified deterministic script findings (when supplied in the audit summary or confirmed by repo checks) take precedence: "
    "NEVER contradict verified deterministic findings, NEVER tell authors to stuff SD/min/CI chains, hardware specs, or secondary decimals back into main prose when they belong in tables/appendix, "
    "and enforce whole-repo consistency across all sections, tables, figures, and appendices.\n"
)


def format_audit_summary_block(audit_summary: str | dict[str, Any] | None, *, max_chars: int = 1_500) -> str:
    """Format an optional compact deterministic full-repo audit summary block for simulated reviewers."""
    if not audit_summary: return ""
    txt = json.dumps(audit_summary, ensure_ascii=False, separators=(",", ":")) if isinstance(audit_summary, dict) else str(audit_summary).strip()
    if not txt: return ""
    clipped = txt[:max_chars].rstrip() + ("…" if len(txt) > max_chars else "")
    return f"--- DETERMINISTIC FULL-REPO AUDIT SUMMARY (PRECEDENCE; DO NOT CONTRADICT) ---\n{clipped}\n--- END AUDIT SUMMARY ---\n"

EVIDENCE_PLACEMENT_CONSTITUTION = (
    "Evidence placement & voice constitution: Every claim must be supported; every number must earn its place in the prose. "
    "Require a clean 4-beat Abstract (Problem -> Causal Motivation explaining why prior work fails -> Top-Level Mechanism -> Compact Results <=25-30% of words, 0-3 numbers). "
    "Do NOT penalize an Abstract for having 0-2 empirical numbers when Tables/Results carry full measurements, and do NOT force Conclusion to replay Abstract numbers. "
    "Penalize result-ledger or mini-rebuttal abstracts (dumping ablation controls, paired-interval caveats, seed/recipe disclaimers, or GPU/kernel specs into the Abstract), "
    "prose reciting table rows cell-by-cell, premature Page-1 caveats, performative blog/lecture register "
    "('Let us pause', 'Here is the catch', 'You might think... But', staged Q&A), and unsupported simplifications that hide reversals or drop scope bounds from the manuscript. "
    "Route each fix to its proper `destination` (`abstract|introduction|method|setup|results|table|limitations|conclusion|appendix|in_place|track1_method`) rather than piling qualifiers onto Page 1.\n"
)

COMPARE_EVIDENCE_PRESERVATION = (
    "Evidence-placement tie-break: When verified claims, scope bounds, and negative results are preserved equally across the full manuscript, prefer the draft with clearer 4-beat Abstract flow, "
    "cleaner evidence placement (fewer redundant table recitations or Page-1 scorecards/rebuttal clutter), and restrained academic voice over denser numbers, defensive hedging, or blog-style prose. "
    "Relocating secondary ablations, paired-interval caveats, seed/recipe qualifiers, or low-level kernel specs OUT of the Abstract into Experiments/Tables/Limitations is proper layering—NEVER flag it as `soundness_regression_in`. "
    "Flag `soundness_regression_in` ONLY when a shorter draft drops a real failure regime, baseline win, cross-zero CI, or required precondition from the manuscript as a whole.\n"
)

EXPOSITION_ISSUES = frozenset({
    "SCORECARD_ABSTRACT", "ABSTRACT_MISSING_MOTIVATION", "ABSTRACT_REBUTTAL_BLOAT", "TABLE_RECITATION",
    "INSIDER_OPENING", "PREMATURE_CAVEAT", "IMPLEMENTATION_FIRST", "CONCLUSION_REPLAY",
    "BLOG_REGISTER", "UNSUPPORTED_SIMPLIFICATION", "SHALLOW_SURFACE_PATCH",
})
DESTINATION_ENUM = frozenset({
    "abstract", "introduction", "method", "setup", "results", "table", "limitations", "conclusion", "appendix", "in_place", "track1_method",
})
_DEST_ALIASES = {"tables": "table", "appendices": "appendix", "intro": "introduction", "exp": "results", "experiments": "results", "track1": "track1_method", "in-place": "in_place"}


def norm_destination(raw: Any) -> str:
    if not isinstance(raw, str): return ""
    k = raw.strip().lower().replace(" ", "_")
    val = _DEST_ALIASES.get(k, k)
    return val if val in DESTINATION_ENUM else ""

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
    "Missing-inference & canonical-method audit (single-pass): Trace the central argument from premise/observation through inference to claim, "
    "and verify one consistent canonical method name across title, abstract, method, tables, and figure legends (flag split method identities). "
    "If a materially missing inference step weakens recovery of the central contribution (or method identity splits across sections), emit at most ONE major blocker with "
    "location = explicit section/subsection, issue = \"[missing_inference] Missing step: ... Recovered claim: ...\", and "
    "fix = smallest evidence-supported inference to state, evidence needed, or claim to narrow (never promote unsupported author intent).\n"
)

REVIEW_ROUTING = (
    "Issue routing & method-paper co-evolution: Route each issue to the smallest effective fix (`method` | `novelty` | `exposition` | `code-audit` | `research`). "
    "If writing cannot be stated cleanly because the method relies on ad-hoc switches, A+B+C patchwork, or unresolved cross-environment reversals, "
    "escalate (`rollback_to_tier1` / `rollback_to_tier2`) and propose the cheapest discriminating probe instead of patching prose.\n"
)

_VENUE_PROFILES: tuple[tuple[re.Pattern[str], str, str, str], ...] = tuple(
    (re.compile(r"(?<![a-z])(?:" + "|".join(keys) + r")(?![a-z])", re.I), trad, tag, role)
    for keys, trad, tag, role in (
        (("acl", "emnlp", "naacl", "eacl", "tacl", "arr"), "Venue tradition (Language Research / ACL ARR): prioritize linguistic/computational question clarity, data provenance, construct validity, concrete error analysis, and a clean dedicated Limitations section (no figures/tables inside Limitations).", "ACL/EMNLP", "Area Chair who only knows standard models like Transformer, BERT, and Llama"),
        (("cvpr", "iccv", "eccv", "tpami", "ijcv"), "Venue tradition (Computer Vision): prioritize observable failure clarity, matched-budget visual/quantitative comparisons, figure readability, and explicit visual failure cases.", "CVPR/ECCV", "Area Chair who only knows standard vision backbones like ResNet, ViT, and Diffusion"),
        (("jmlr",), "Venue tradition (Archival ML / JMLR): prioritize complete formal definitions, tight proof conditions, counterexamples, and thorough systematic empirical boundaries.", "JMLR", "action editor who expects exact formal definitions, tight proof conditions, and clear boundaries"),
        (("icml", "neurips", "nips", "iclr", "neural information processing systems"), "Venue tradition (General ML / ICML-NeurIPS-ICLR): prioritize the unresolved learning discrepancy, discriminating controls against the closest competing explanation, assumptions, and generalization boundaries.", "ICML/NeurIPS/ICLR", "advisor who only knows standard models like Mamba and ViT"),
        (("mlsys", "osdi", "sosp", "asplos", "nsdi", "systems"), "Venue tradition (Systems & Efficiency): prioritize real workload bottlenecks, matched implementation baselines, end-to-end wall-clock/memory accounting, and regimes where speedup disappears.", "MLSys/OSDI", "systems chair who only knows standard Transformer training and KV-cache serving workloads"),
        (("nature", "science", "nmi"), "Venue tradition (General Science / Archival): prioritize broad scientific significance independent of model naming, multiple converging lines of evidence, rival explanations, and explicit scope boundaries.", "Nature/Science", "senior editor reading outside the subfield who expects broad scientific significance without ML jargon"),
    )
)


def _venue_profile(venue: str) -> tuple[str, str, str, str]:
    v = " ".join(str(venue or "").split())[:80] or "ICML"
    trad, tag, role = next(((t, tg, r) for pat, t, tg, r in _VENUE_PROFILES if pat.search(v)), _VENUE_PROFILES[3][1:])
    return v, trad, tag, role


def venue_tradition_clause(venue: str) -> str:
    """Return a 1-line clinical calibration cue for the target venue family."""
    return _venue_profile(venue)[1] + "\n"


def pitch_advisor_clause(venue: str) -> str:
    """Return a venue-calibrated 45-second cold-advisor persona sentence for Gate 1 pitch."""
    v, _, tag, role = _venue_profile(venue)
    return f"You are a busy {v if tag.lower() in v.lower() else f'{v} ({tag})'} {role}."


_BUNDLE_SECRET_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{30,}|Bearer\s+[A-Za-z0-9._-]{24,})\b")
_BUNDLE_HOME_RE = re.compile(r"(?:[A-Za-z]:[/\\]{1,4}U" + r"sers[/\\]{1,4}[^/\s\\\"']+|/U" + r"sers/[A-Za-z0-9._-]+/|/ho" + r"me/[A-Za-z0-9._-]+/)")


def scrub_bundle_bytes(raw: bytes) -> tuple[bytes, int]:
    """Redact API tokens and local user-home paths from UTF-8 text before staging into an isolated audit bundle."""
    try: txt = raw.decode("utf-8")
    except UnicodeDecodeError: return raw, 0
    txt, n1 = _BUNDLE_SECRET_RE.subn("<REDACTED_SECRET>", txt)
    txt, n2 = _BUNDLE_HOME_RE.subn("<REDACTED_HOME>/", txt)
    return (txt.encode("utf-8"), n1 + n2) if (n1 + n2) else (raw, 0)


def stage_code_files(code_paths: list[Path], code_root: Path, *, skip_dirs: frozenset[str], exts: frozenset[str], max_bytes: int) -> dict[str, Any]:
    """Copy code files into an isolated bundle with collision-free paths, symlink containment, and secret scrubbing."""
    import hashlib
    hasher, copied, seen_dest = hashlib.sha256(), [], set()
    skipped_too_big, skipped_outside, missing_paths, redacted_files = [], [], [], []
    def _unique_rel(cand: str, parent_hint: str) -> str:
        if cand not in seen_dest: return cand
        p = Path(cand)
        hinted = (Path(f"{parent_hint}__{p.parts[0]}") / Path(*p.parts[1:])).as_posix() if parent_hint else cand
        if hinted not in seen_dest: return hinted
        idx = 2
        while (alt := f"{p.parent.as_posix()}/{p.stem}__{idx}{p.suffix}".lstrip("./") if str(p.parent) != "." else f"{p.stem}__{idx}{p.suffix}") in seen_dest: idx += 1
        return alt
    def _emit_file(sp_file: Path, dest_rel: str, parent_hint: str) -> None:
        sz = sp_file.stat().st_size
        if sz > max_bytes: skipped_too_big.append({"path": dest_rel, "size_mb": round(sz / 1048576.0, 2)}); return
        safe_rel = _unique_rel(dest_rel, parent_hint); seen_dest.add(safe_rel)
        raw, red_n = scrub_bundle_bytes(sp_file.read_bytes())
        if red_n: redacted_files.append(safe_rel)
        dst = code_root / safe_rel; dst.parent.mkdir(parents=True, exist_ok=True); dst.write_bytes(raw)
        hasher.update(safe_rel.encode("utf-8") + b"\0" + raw); copied.append(safe_rel)
    for src in code_paths:
        sp = src.expanduser().resolve()
        if not sp.exists(): missing_paths.append(str(src)); continue
        if sp.is_file(): _emit_file(sp, sp.name, sp.parent.name); continue
        root_label = _unique_rel(sp.name, sp.parent.name) if any(c.startswith(sp.name + "/") for c in seen_dest) else sp.name
        for p in sorted(sp.rglob("*")):
            if not p.is_file(): continue
            try:
                resolved = p.resolve()
                if not resolved.is_relative_to(sp): skipped_outside.append(str(p)); continue
            except OSError: skipped_outside.append(str(p)); continue
            rel = p.relative_to(sp)
            if any(part in skip_dirs or part.startswith(".git") for part in rel.parts[:-1]) or p.suffix.lower() not in exts: continue
            _emit_file(resolved, (Path(root_label) / rel).as_posix(), sp.parent.name)
    return {"code_sha256": hasher.hexdigest()[:16], "copied": copied, "missing_paths": missing_paths, "skipped_too_big": skipped_too_big, "skipped_outside": skipped_outside, "redacted_files": redacted_files}


def archetype_rubric_clause(arch: str, *, mode: str = "review") -> str:
    if arch == "method":
        return (
            "Archetype=method (Method-First Review): evaluate this manuscript as a Method paper. "
            "NEVER penalize it for lacking a coined 'empirical law' or 2-point metric counterexample; set `common_sense_counterexample` to `'none'` unless a claimed mathematical bound/invariance fails a concrete edge case. "
            "Use `big_discovery_one_liner` for the 1-sentence core technical mechanism & structural root cause solved, and set `patchwork_bloat_flag: true` ONLY if components do not trace 1-to-1 to the diagnosed failure. "
            "Check: (1) concrete prior structural failure (no strawman), (2) 1-to-1 causal alignment (`failure <-> component <-> ablation`), (3) matched-budget baselines & component ablations, (4) clinical scholarly tone (flag wooden checklist central questions and internal research slogan lecturing). "
            "In `amplify_moves`, help tighten structural alignment and elevate buried empirical wins.\n"
        )
    if arch == "discovery":
        return "Archetype=discovery: verify the empirical phenomenon, operational measurement, rival-explanation control, and boundary conditions.\n"
    return "Archetype=hybrid: verify both the diagnosed failure mechanism/control AND the 1-to-1 link to the proposed fix.\n"


def tier_rubric_clause(tier: str) -> str:
    t = (tier or "all").strip().lower()
    if t == "method":
        return (
            "Review Tier=method (Method & Scientific Soundness ONLY): evaluate strictly algorithmic unity (whether the method relies on ad-hoc per-regime switches or optional add-ons), "
            "causal attribution, matched-budget baselines, 1-to-1 ablations, failure regimes, and numerical consistency. "
            "IGNORE prose style, punctuation, caption length, and layout polish; score `score_6` and `subscores.method` strictly on methodological soundness.\n"
        )
    if t == "novelty":
        return (
            "Review Tier=novelty (Novelty, Positioning & Scope Structure ONLY): evaluate differentiation from the closest published work, "
            "clarity of the central technical advance without strawmanning, contribution salience, exhibit hierarchy (one question per table, pruning superseded legacy tasks), "
            "and buried high-value evidence. IGNORE sentence-level copyediting and minor layout polish; report overall `score_6` (1-6) and `subscores.novelty`. "
            "If structural analysis exposes an ununified method or missing decisive control, set `escalation_needed` to `rollback_to_tier1` with a concise `escalation_reason`.\n"
        )
    if t == "exposition":
        return (
            "Review Tier=exposition (Human Readability, Tables & Presentation ONLY): evaluate plain scholarly prose, natural-language Method exposition "
            "(flag inline-math clutter, coined compound jargon, and stray monospace code tokens), 3-layer abstraction discipline, separation of Main Results vs. Ablation tables, concise captions, visual clarity, AI-slop tells, "
            "and close-read precision (5+ combined cross-section close-read defects—symbols/indices, first-use grounding or coined headings, claim-exhibit mismatches, ghost claims/hidden confounders, or abstraction-layering leaks—aggregate into 1 major presentation blocker). Report overall `score_6` (1-6) and `subscores.exposition`. Do NOT prescribe new experiments directly; "
            "if a passage cannot be stated cleanly because the underlying framing/table structure or method itself is flawed, set `escalation_needed` to `rollback_to_tier2` or `rollback_to_tier1` with `escalation_reason` so the author can approve rollback.\n"
        )
    return (
        "Review Tier=all (Full Separated Evaluation): score Method & Soundness (`subscores.method`), Novelty & Positioning (`subscores.novelty`), "
        "and Exposition & Readability (`subscores.exposition`) independently on 1-6 scales alongside overall `score_6`, keeping method defects, novelty gaps, and prose issues strictly separated. "
        "Set `escalation_needed` (`none|rollback_to_tier2|rollback_to_tier1`) if prose or framing defects stem from deeper structural or methodological flaws.\n"
    )


def build_tier_prompt_tail(tier: str, *, taste_header: str = "", focus: str = "", audit_summary: str | dict[str, Any] | None = None) -> str:
    """Emit strictly tier-scoped instructions and JSON schema so Method/Novelty rounds never mix prose checks."""
    t = (tier or "all").strip().lower()
    threat_hint = "exact main claim invalidated (or close-read credibility for an aggregated 5+ close-read blocker)" if t in ("exposition", "all") else "exact main claim invalidated"
    blocker_rule = (
        f"Blocker discipline (at most 5 major/fatal blockers): every critical/major blocker MUST name `threatens` ({threat_hint}), "
        "`destination` (`table|appendix|setup|limitations|abstract|introduction|method|results|conclusion|in_place|track1_method`—route multi-seed SD/min, paired CIs/p-values, and hardware/VRAM grids to `table` or `appendix`, NEVER prose), "
        "`search_quote` (exact verbatim Ctrl+F quote from manuscript—never rely on bare line numbers alone), "
        "and `cheapest_fix` (`change-premise|narrow|delete|reword-definition|reaggregate|experiment`—propose `experiment` ONLY when no publishable narrowed claim survives without it).\n"
    )
    ai_slop_rule = (
        EVIDENCE_PLACEMENT_CONSTITUTION
        + "AI-slop & readability audit: inspect for LLM tells (delve/pivotal/seamlessly/paradigm shift, mechanical transitions, "
        "blog/lecture theatrics, pseudo-math inline `$...$` soup, raw monospace code identifiers, mixed-purpose tables, "
        "result-ledger abstracts/conclusions, prose reciting tables—flag cell-by-cell prose table recitation as a `presentation` blocker, literal Chinese translations, dense caption walls) and report `ai_slop_risk` (`low|medium|high`) + concrete `ai_slop_tells` quotes. "
        "Close-read & layering aggregation: when 5+ combined cross-section close-read defects occur (summing undefined/overloaded symbols or index mismatches, ungrounded first-use terms or coined compound headings, claim-exhibit mismatches, ghost claims/hidden confounders, and abstraction-layering leaks such as premature equations/constants/scheduling in Abstract/Intro/Conclusion or rebuttal tone/appendix specs in Experiments), emit 1 `major` `presentation` blocker with `threatens=\"close-read credibility\"`, `destination=\"in_place\"`, and whole-paragraph rewrite guidance.\n"
    )
    det_clause = DETERMINISTIC_PRECEDENCE_CONTRACT + format_audit_summary_block(audit_summary)
    focus_line = f"Extra focus: {focus}\n" if focus else ""
    blocker_schema = (
        '"blockers": [{"severity": "fatal|major|minor", "kind": "evidence|presentation", "destination": "table|appendix|setup|limitations|abstract|introduction|method|results|conclusion|in_place|track1_method", '
        f'"threatens": "{threat_hint}", "cheapest_fix": "change-premise|narrow|delete|reword-definition|reaggregate|experiment", '
        '"cheapest_fix_why": "...", "location": "...", "search_quote": "exact verbatim Ctrl+F quote from manuscript", "issue": "...", "fix": "..."}], '
    )
    if t == "method":
        return (
            REVIEW_ROUTING + det_clause + blocker_rule + taste_header + focus_line
            + 'Return STRICT JSON only:\n{"score_6": 1-6, "subscores": {"method": 1-6}, "confidence": 1-5, "claim_alignment": "supported|partial|overclaimed|undersold", '
            + '"summary": "...", "peak_contribution": "1-sentence sharpest verified contribution", "big_discovery_one_liner": "1-sentence core technical mechanism/discovery", "patchwork_bloat_flag": false, '
            + '"common_sense_counterexample": "minimal 2-point counterexample or \'none\'", "strengths": [...], "weaknesses": [...], ' + blocker_schema + '"sources_consulted": [...]}\n\n'
        )
    if t == "novelty":
        return (
            REVIEW_ROUTING + det_clause + "Flag both overclaiming AND timid underselling of verified wins; identify buried high-value evidence and concrete amplification moves.\n"
            + blocker_rule + taste_header + focus_line
            + 'Return STRICT JSON only:\n{"score_6": 1-6, "subscores": {"novelty": 1-6}, "confidence": 1-5, "claim_alignment": "supported|partial|overclaimed|undersold", '
            + '"summary": "...", "peak_contribution": "1-sentence sharpest verified contribution", "big_discovery_one_liner": "1-sentence core technical mechanism/discovery", "patchwork_bloat_flag": false, '
            + '"escalation_needed": "none|rollback_to_tier1", "escalation_reason": "empty if none; concrete method defect requiring rollback", "strengths": [...], "weaknesses": [...], "buried_assets": [...], '
            + '"amplify_moves": [{"lever": "framing|exhibit|contrast|scope", "location": "...", "action": "...", "why_5_to_6": "..."}], ' + blocker_schema + '"sources_consulted": [...]}\n\n'
        )
    if t == "exposition":
        return (
            ai_slop_rule + REVIEW_ROUTING + det_clause + blocker_rule + taste_header + focus_line
            + 'Return STRICT JSON only:\n{"score_6": 1-6, "subscores": {"exposition": 1-6}, "confidence": 1-5, "claim_alignment": "supported|partial|overclaimed|undersold", '
            + '"summary": "...", "ai_slop_risk": "low|medium|high", "ai_slop_tells": ["exact quote or layout tell"], "escalation_needed": "none|rollback_to_tier2|rollback_to_tier1", '
            + '"escalation_reason": "empty if none; deeper framing/method root cause", "strengths": [...], "weaknesses": [...], "buried_assets": [...], '
            + '"amplify_moves": [{"lever": "framing|exhibit|contrast|scope", "location": "...", "action": "...", "why_5_to_6": "..."}], ' + blocker_schema + '"sources_consulted": [...]}\n\n'
        )
    return (
        REVIEW_RUBRIC + REVIEW_ROUTING + det_clause
        + "Apply readable clinical precision: flag both hype/overclaiming AND timid underselling of verified wins; identify buried high-value evidence and concrete 4/6->5-6/6 amplification moves grounded strictly in evidence.\n"
        + ai_slop_rule + blocker_rule + taste_header + focus_line
        + 'Return STRICT JSON only:\n{"score_6": 1-6, "subscores": {"method": 1-6, "novelty": 1-6, "exposition": 1-6, "question_tension": 1-6, "evidence_validity": 1-6}, "confidence": 1-5, "claim_alignment": "supported|partial|overclaimed|undersold", '
        + '"summary": "...", "peak_contribution": "1-sentence sharpest verified contribution", "big_discovery_one_liner": "1-sentence stripped-down core mechanism/discovery (flag patchwork_bloat_flag only if components are disconnected)", '
        + '"patchwork_bloat_flag": false, "common_sense_counterexample": "minimal 2-point counterexample or \'none\'", "ai_slop_risk": "low|medium|high", "ai_slop_tells": ["exact quote or caption/layout readability tell if medium/high"], '
        + '"escalation_needed": "none|rollback_to_tier2|rollback_to_tier1", "escalation_reason": "empty if none; concrete root cause requiring author rollback", "strengths": [...], "weaknesses": [...], "buried_assets": [...], '
        + '"amplify_moves": [{"lever": "framing|exhibit|contrast|scope", "location": "...", "action": "...", "why_5_to_6": "..."}], ' + blocker_schema + '"sources_consulted": [...]}\n\n'
    )


def build_code_audit_prompt(*, env_boundary: str = "", venue: str = "ICML", with_paper: bool = False, file_list: list[str] | None = None, skipped_too_big: list[dict] | None = None, prior_open_issues: list[dict] | None = None, diff_excerpt: str = "") -> str:
    files_preview = ", ".join((file_list or [])[:40])
    sk_list = ", ".join(f"{s['path']} ({s['size_mb']} MB)" for s in (skipped_too_big or [])[:15])
    skipped_clause = f"SKIPPED OVER-SIZE FILES (not in bundle; never assume clean): {sk_list}\n" if sk_list else ""
    paper_clause = (
        "\nAlso inspect `paper.tex` in the current directory and verify the code computes exactly what the paper defines (formulas, metric averaging axis/denominator, baseline budgets/settings, splits, seeds, CI calculation); report each mismatch with both code line and paper section.\n"
        if with_paper else "\nNo paper is provided; evaluate whether the code and result files are scientifically trustworthy on their own.\n"
    )
    if prior_open_issues is not None:
        prior_lines = "\n".join(f"- [{it.get('id', f'C{i}')}] ({it.get('severity')}) {it.get('where')}: {it.get('summary')}" for i, it in enumerate(prior_open_issues, 1)) or "(none)"
        diff_block = f"\nRecent diff excerpt:\n{diff_excerpt[:8000]}\n" if diff_excerpt else ""
        return (
            f"You are performing an INCREMENTAL CODE-AUDIT RE-CHECK for {venue} under `code/`.\n"
            f"{env_boundary}Available files (first 40): {files_preview}\n{skipped_clause}"
            f"Prior open critical/major findings to verify:\n{prior_lines}\n{diff_block}{paper_clause}"
            "Rules: mark each prior ID as `resolved` or `still_open`; raise NEW critical/major issues ONLY in changed code; put any unrelated discoveries in non-blocking `later`.\n"
            'Return STRICT JSON only:\n{"soundness_5": 1-5, "summary": "...", "resolved_ids": [...], "still_open_ids": [...], '
            '"issues": [{"id": "C1", "severity": "critical|major|minor", "fix_type": "code|experiment|paper_mismatch", "where": "code/file.py:line", "summary": "...", "pattern": "...", "smoke_assertion": "..."}], '
            '"later": [{"where": "...", "summary": "..."}], "sources_consulted": [...]}\n'
        )
    return (
        f"You are auditing the experiment code and result files behind an ML paper for {venue} under `code/` in the current directory.\n"
        f"{env_boundary}Available files (first 40): {files_preview}\n{skipped_clause}"
        "Check these 11 high-damage failure classes (most damaging first):\n"
        "1. Leakage (train/test/tuning overlap, future info, full-dataset preprocessing).\n"
        "2. Unfair comparison (mismatched budgets/tuning/operating points, missing trivial baseline).\n"
        "3. Metric errors (wrong averaging axis/denominator, dropped failures, best-of-N reported as mean).\n"
        "4. Statistics (single seed as trend, wrong CI unit, seeds not actually changing runs).\n"
        "5. Compute/FLOP/param/token accounting asymmetry across methods.\n"
        "6. Result provenance (hard-coded numbers, stale unreferenced JSONs, self-certified flags instead of recomputation).\n"
        "7. Silent failures (caught exceptions dropping samples, NaNs->0, asymmetric truncation).\n"
        "8. Two paths (`--smoke` mocking/skipping full path; diverging reference vs table-generating code).\n"
        "9. Hidden winning controls (a baseline/control in results beating the presented main method).\n"
        "10. Method-to-code parity (every equation, module, and hyperparameter described in paper.tex must map to exact code lines; flag missing or differing implementations).\n"
        "11. Scoring symmetry (verify main method and every baseline pass through identical scoring scripts, metric settings, judge prompts/inputs, and evaluation splits).\n"
        f"{paper_clause}For every issue include `pattern` (how to grep for the whole class) and `smoke_assertion` (1-line check).\n"
        'Return STRICT JSON only:\n{"soundness_5": 1-5, "summary": "...", "issues": [{"id": "C1", "severity": "critical|major|minor", "fix_type": "code|experiment|paper_mismatch", "where": "code/file.py:line", "summary": "...", "pattern": "...", "smoke_assertion": "..."}], "sources_consulted": [...]}\n'
    )


def validate_code_audit_payload(parsed: dict | None, *, prior_open: list[dict] | None = None) -> tuple[bool, list[dict], list[str], list[str], list[str], str]:
    """Validate structured code-audit response schema and persistent prior-blocker set O_{t+1} = (O_t \\ R_t) U N_t."""
    sev_rank = {"fatal": 0, "critical": 0, "major": 1, "minor": 2}
    def _strict_ids(raw: Any, field: str) -> tuple[list[str] | None, str]:
        if raw is None: return [], ""
        if not isinstance(raw, list): return None, f"malformed `{field}`: expected list of non-blank IDs"
        out: list[str] = []
        for x in raw:
            if not isinstance(x, str) or not x.strip(): return None, f"blank or non-string ID in `{field}`"
            s = x.strip()
            if s in out: return None, f"duplicate ID {s!r} in `{field}`"
            out.append(s)
        return out, ""
    prior_ids: list[str] = []
    for it in (prior_open or []):
        pid = str(it.get("id") or "").strip() if isinstance(it, dict) else (it.strip() if isinstance(it, str) else "")
        if not pid: return False, list(prior_open or []), [], [], [], "ambiguous prior blocker with blank ID"
        if pid in prior_ids: return False, list(prior_open or []), [], list(dict.fromkeys(prior_ids)), [], f"ambiguous duplicate prior blocker ID: {pid!r}"
        prior_ids.append(pid)
    def _fail(msg: str) -> tuple[bool, list[dict], list[str], list[str], list[str], str]:
        return False, list(prior_open or []), [], list(prior_ids), [], msg
    if not isinstance(parsed, dict): return _fail("missing or non-JSON code-audit response")
    if "issues" not in parsed or not isinstance(parsed.get("issues"), list): return _fail("incomplete code-audit schema: missing required `issues` list")
    s5 = parsed.get("soundness_5")
    if not isinstance(s5, (int, float)) or isinstance(s5, bool) or not (1.0 <= float(s5) <= 5.0): return _fail("incomplete code-audit schema: missing valid numeric `soundness_5` (1-5)")
    issues, seen_iids = [], set()
    for idx, it in enumerate(parsed.get("issues") or [], 1):
        if not isinstance(it, dict) or not str(it.get("summary") or "").strip(): return _fail(f"malformed code-audit issue #{idx}: expected object with non-empty `summary`")
        if "id" in it and (not isinstance(it.get("id"), str) or not it["id"].strip()): return _fail(f"malformed code-audit issue #{idx}: blank or non-string finding `id`")
        raw_id = it["id"].strip() if "id" in it else f"C{idx}"
        if raw_id in seen_iids: return _fail(f"duplicate code-audit finding `id`: {raw_id!r}")
        seen_iids.add(raw_id)
        sev = str(it.get("severity") or "major").lower()
        issues.append({"id": raw_id, "severity": sev if sev in sev_rank else "major", "fix_type": str(it.get("fix_type") or "code"), "where": str(it.get("where") or "").strip(), "summary": str(it.get("summary") or "").strip(), "pattern": str(it.get("pattern") or "").strip(), "smoke_assertion": str(it.get("smoke_assertion") or "").strip()})
    resolved_ids, r_err = _strict_ids(parsed.get("resolved_ids"), "resolved_ids")
    if resolved_ids is None: return _fail(r_err)
    still_open_raw, s_err = _strict_ids(parsed.get("still_open_ids"), "still_open_ids")
    if still_open_raw is None: return _fail(s_err)
    overlap = set(resolved_ids) & set(still_open_raw)
    if overlap: return _fail(f"contradictory blocker ID(s) in both resolved_ids and still_open_ids: {sorted(overlap)}")
    if prior_ids:
        unknown_res = [rid for rid in resolved_ids if rid not in set(prior_ids)]
        if unknown_res: return _fail(f"unknown resolved blocker ID(s) absent from prior open set: {unknown_res}")
    elif resolved_ids: return _fail(f"resolved_ids provided without prior open blockers: {resolved_ids}")
    still_open, missing_prior = list(still_open_raw), []
    accounted = set(resolved_ids) | set(still_open)
    for pid in prior_ids:
        if pid not in accounted: missing_prior.append(pid); still_open.append(pid)
    return True, issues, resolved_ids, still_open, missing_prior, ""


PITCH_KEYS = frozenset({"open_problem", "why_prior_fail", "one_change", "lab_bookkeeping", "ready_to_draft"})


def validate_pitch_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    """Enforce exact 5-key Stage 0 Cold-Advisor pitch schema and strict value types."""
    def _fail(err: str) -> tuple[bool, dict[str, Any], str]:
        return False, {"open_problem": "", "why_prior_fail": "unclear", "one_change": "", "lab_bookkeeping": [err], "ready_to_draft": False}, err
    if not isinstance(parsed, dict): return _fail("pitch response is not a valid JSON object")
    keys = set(parsed.keys())
    if keys != PITCH_KEYS: return _fail(f"pitch JSON keys mismatch (missing={sorted(PITCH_KEYS - keys)}, extra={sorted(keys - PITCH_KEYS)})")
    cleaned: dict[str, Any] = {}
    for k in ("open_problem", "why_prior_fail", "one_change"):
        v = parsed.get(k)
        if not isinstance(v, str) or not v.strip(): return _fail(f"pitch.{k} must be a non-empty string")
        cleaned[k] = v.strip()
    lb, rtd = parsed.get("lab_bookkeeping"), parsed.get("ready_to_draft")
    if not isinstance(lb, list) or not all(isinstance(x, str) for x in lb): return _fail("pitch.lab_bookkeeping must be a list of strings")
    if type(rtd) is not bool: return _fail("pitch.ready_to_draft must be a boolean")
    cleaned["lab_bookkeeping"], cleaned["ready_to_draft"] = [x.strip() for x in lb if x.strip()], rtd
    return True, cleaned, ""


CLOSEREAD_DEFECT_CLASSES = frozenset({"symbol_index", "grounding_jargon", "parity_confounder", "layering", "paragraph_unity"})


def build_closeread_prompt(section_title: str, section_text: str, manifest: str, *, venue: str = "ICML", focus: str = "", section_idx: int = 1, total_sections: int = 1, env_boundary: str = "", audit_summary: str | dict[str, Any] | None = None) -> str:
    """Build an isolated single-section close-read prompt with cross-section manifest, audit precedence & no 5-item cap."""
    focus_line = f"Extra focus: {focus}\n" if focus else ""
    det_clause = DETERMINISTIC_PRECEDENCE_CONTRACT + format_audit_summary_block(audit_summary)
    return (
        f"You are performing an adversarial single-section close-read ({section_idx}/{total_sections}: {section_title}) for {venue}.\n{env_boundary}{venue_tradition_clause(venue)}{det_clause}"
        "NO 5-item cap: list EVERY concrete defect found in this section; never merge or drop real defects. Check 5 classes against this section and the Cross-Section Symbol & Exhibit Manifest below:\n"
        "1. `symbol_index` (undefined/overloaded symbols, 0-vs-1 index drift, bound mismatches, unreachable preconditions); 2. `grounding_jargon` (metrics/ablations/shorthand cited before definition, coined compound headings, non-standard jargon, leaked internal codenames); 3. `parity_confounder` (claim-exhibit-appendix mismatches vs manifest, orphan caption columns, ghost claims, hidden confounders); 4. `layering` (premature equations/constants/scheduling in Abstract/Intro/Conclusion; rebuttal tone or appendix specs in Experiments); 5. `paragraph_unity` (multi-topic paragraphs or caveat/patch grafts -> table-first relocation + whole-paragraph rewrite).\n"
        "Repo-wide sibling sweep (MANDATORY): for EVERY defect class found, provide `sibling_sweep` naming the exact pattern/scope to sweep across ALL other sections, tables, and appendices so sibling defects are fixed in one pass.\n"
        f'{focus_line}Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n{{"section": "...", "verdict": "PASS|FIX", "summary": "...", "defects": [{{"severity": "fatal|major|minor", "defect_class": "symbol_index|grounding_jargon|parity_confounder|layering|paragraph_unity", "location": "...", "search_quote": "exact verbatim quote", "issue": "...", "fix": "...", "sibling_sweep": "repo-wide pattern/scope to check sibling occurrences"}}]}}\n\n'
        f"--- CROSS-SECTION SYMBOL & EXHIBIT MANIFEST ---\n{manifest}\n--- SECTION {section_idx}/{total_sections}: {section_title} ---\n{section_text}\n--- END ---"
    )


def _one_line(val: Any, limit: int | None = None) -> str:
    s = " ".join(str("" if val is None else val).splitlines()).strip()
    return s if limit is None else s[:limit]


def _as_list(val: Any) -> list[Any]:
    return list(val) if isinstance(val, list) else ([] if val in (None, "") else [val])


def format_review_compact(payload: dict[str, Any], *, out_dir: Path | None = None) -> str:
    """Render a <=20 physical-line chief-editor digest from real panel/pitch/compare/code-audit JSON."""
    mode = _one_line(payload.get("mode") or ("compare" if payload.get("verdict") else "review"), 32)
    ok_lbl = "PASS" if payload.get("ok", True) else "FAIL"
    if mode == "pitch":
        p = payload.get("pitch") if isinstance(payload.get("pitch"), dict) else {}
        lines = [f"PITCH_DIGEST [{ok_lbl}] ready_to_draft={_one_line(p.get('ready_to_draft', 'dry_run' if payload.get('dry_run') else '?'), 16)}"]
        if payload.get("schema_error"): lines.append(f"  schema_error: {_one_line(payload['schema_error'], 160)}")
        lines.extend(f"  {k}: {_one_line(p[k], 140)}" for k in ("open_problem", "why_prior_fail", "one_change") if p.get(k))
        lines.extend(f"  [bookkeeping] {_one_line(x, 130)}" for x in _as_list(p.get("lab_bookkeeping"))[:5])
    else:
        sb = payload.get("scoreboard") if isinstance(payload.get("scoreboard"), dict) else {}
        tri = payload.get("triage") if isinstance(payload.get("triage"), dict) else {}
        subs = payload.get("subscores") if isinstance(payload.get("subscores"), dict) else ({k: sb[k] for k in ("method", "novelty", "exposition") if k in sb} if sb else {})
        overall = payload.get("consensus_score_6", sb.get("overall_score_6", payload.get("overall_score_6", "?")))
        hstop = _one_line(payload.get("hard_stop"), 32) if payload.get("hard_stop") else ""
        hdr = f"REVIEW_DIGEST [{'STOP' if hstop else ok_lbl}] mode={mode} tier={_one_line(payload.get('tier') or sb.get('current_tier') or 'all', 24)}"
        if payload.get("review_round") is not None: hdr += f" round={_one_line(payload['review_round'], 12)}"
        if hstop: hdr += f" hard_stop={hstop}"
        elif mode in ("review", "freeze"): hdr += f" overall={_one_line(overall, 12)}/6 (method={_one_line(subs.get('method', '?'), 12)} novelty={_one_line(subs.get('novelty', '?'), 12)} exposition={_one_line(subs.get('exposition', '?'), 12)})"
        elif mode == "compare": hdr += f" verdict={_one_line(payload.get('verdict', '?'), 40)}"
        elif "code-audit" in mode: hdr += f" clean={_one_line(payload.get('clean', '?'), 12)} blocking={_one_line(payload.get('blocking_count', 0), 12)}"
        elif mode == "closeread": hdr += f" sections={_one_line(payload.get('sections_audited', '?'), 8)}/{_one_line(payload.get('total_sections', '?'), 8)} micro_defects={_one_line(payload.get('total_micro_defects', 0), 8)} freeze={_one_line('dry_run' if payload.get('dry_run') else payload.get('freeze_allowed', '?'), 8)}"
        lines = [hdr]
        esc = sb.get("escalation_needed")
        meta = [f"{k}={_one_line(v, 48)}" for k, v in (("hard_stop", hstop or None), ("recommended_track", payload.get("recommended_track") or tri.get("recommended_track")), ("ai_slop_risk", tri.get("ai_slop_risk") or payload.get("ai_slop_risk")), ("escalation", esc if esc not in (None, "", "none") else None)) if v not in (None, "")]
        if meta: lines.append("GATES " + " ".join(meta))
        if payload.get("message"): lines.append(f"  ACTION: {_one_line(payload['message'], 220)}")
        raw_blk = _as_list(tri.get("evidence_blockers")) + _as_list(tri.get("prose_blockers")) or _as_list(payload.get("issues")) or _as_list(payload.get("defects")) or _as_list(payload.get("blockers"))
        for it in raw_blk[:5]:
            if isinstance(it, dict):
                raw_sq, dst = it.get("search_quote"), norm_destination(it.get("destination"))
                sq = max((ln.strip() for ln in raw_sq.splitlines() if ln.strip()), key=len, default="")[:56] if isinstance(raw_sq, str) else ""
                lines.append(f"  [{_one_line(it.get('severity') or 'major', 16)}/{_one_line(it.get('kind') or it.get('fix_type') or 'review', 20)}{f' -> {dst}' if dst else ''}] {_one_line(it.get('location') or it.get('where') or '-', 48)}: {_one_line(it.get('issue') or it.get('summary') or '', 95)}" + (f' [Search: "{sq}"]' if sq else ""))
            else:
                lines.append(f"  - {_one_line(it, 130)}")
        if len(raw_blk) > 5: lines.append(f"  ... +{len(raw_blk) - 5} more item(s) in full report")
    footer = f"FULL_REPORT: {_one_line(out_dir)}" if out_dir is not None else None
    phys = [ln for row in lines for ln in (row.splitlines() or [""])][: (19 if footer else 20)]
    if footer: phys.append(footer)
    return "\n".join(phys[:20]) + "\n"
