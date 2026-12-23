"""Clinical blind-review rubric constants & venue calibration (0 LLM tokens).

Pure-constant helper module imported by `review_triage_lib.py` and `review_panel.py`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

THREE_TIER_EVIDENCE_ROUTING = "3-tier evidence routing: Main Prose owns causal claim + 1-2 load-bearing anchors; Main Table owns clean primary comparison (<=1 metric/cell, no \\resizebox cramming); Appendix owns full grids, SD/min/CI chains, hardware specs, and secondary ablations.\n"
DETERMINISTIC_PRECEDENCE_CONTRACT = (
    "Deterministic-scorecard precedence & non-contradiction: " + THREE_TIER_EVIDENCE_ROUTING
    + "Verified deterministic script findings (when supplied in the audit summary or confirmed by repo checks) take precedence: NEVER contradict verified deterministic findings, NEVER tell authors to stuff SD/min/CI chains, hardware specs, or secondary decimals back into main prose when they belong in tables/appendix, and enforce whole-repo consistency across all sections, tables, figures, and appendices.\n"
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
    "Evidence-placement tie-break: When verified claims, scope bounds, and real negative results are preserved across the full manuscript, prefer the draft with sharper closest-prior failure contrast, clearer 1-sentence core insight, clean 4-beat Abstract flow, and restrained human-readable academic voice over lawyer-caveat hedging, redundant table recitations, or Page-1 scorecards. "
    "Amputating dead scaffolding, cutting defensive disclaimer clutter, or relocating secondary controls/CIs/specs OUT of Page 1 into Experiments/Tables/Limitations is proper elevation—NEVER flag it as `soundness_regression_in`. "
    "Flag `soundness_regression_in` ONLY for factual contradictions, unmatched-budget claims, or dropping a real failure regime, baseline win, cross-zero CI, or required precondition. Flag `contribution_dilution_in` when incremental caveat-patching dulls why prior work fails or blurs the verified core insight.\n"
)
EXPOSITION_ISSUES = frozenset({"SCORECARD_ABSTRACT", "ABSTRACT_MISSING_MOTIVATION", "ABSTRACT_REBUTTAL_BLOAT", "TABLE_RECITATION", "INSIDER_OPENING", "PREMATURE_CAVEAT", "IMPLEMENTATION_FIRST", "CONCLUSION_REPLAY", "BLOG_REGISTER", "UNSUPPORTED_SIMPLIFICATION", "SHALLOW_SURFACE_PATCH"})
DESTINATION_ENUM = frozenset({"abstract", "introduction", "method", "setup", "results", "table", "limitations", "conclusion", "appendix", "in_place", "track1_method"})
CHEAPEST_FIX_ORDER = ("amputate-reframe", "change-premise", "narrow", "delete", "reword-definition", "reaggregate", "experiment")
CHEAPEST_FIX_ENUM, _CHEAPEST_FIX_PIPE = frozenset(CHEAPEST_FIX_ORDER), "|".join(CHEAPEST_FIX_ORDER)
_DEST_ALIASES = {"tables": "table", "appendices": "appendix", "intro": "introduction", "exp": "results", "experiments": "results", "track1": "track1_method", "in-place": "in_place"}


def norm_destination(raw: Any) -> str:
    if not isinstance(raw, str): return ""
    k = raw.strip().lower().replace(" ", "_")
    val = _DEST_ALIASES.get(k, k)
    return val if val in DESTINATION_ENUM else ""

REVIEW_RUBRIC = (
    "Five-dimension human-reader & clinical anchors (1-6 independently; mark NA if required material is inaccessible; never average away a contradiction or missing decisive control):\n"
    "- QUESTION & STRUCTURAL TENSION: 1 absent | 2 topic only | 3 gap asserted | 4 closest prior named (where it works + exact failure regime) | 5 competing expectations + concrete failure evidence | 6 sharp causal tension a human reader immediately cares about.\n"
    "- MECHANISM & FIDELITY: 1 contradictory | 2 operation unspecified | 3 incomplete | 4 computation reproducible | 5 mechanism links 1-to-1 to the diagnosed failure | 6 derivation, implementation & core insight agree.\n"
    "- NOVELTY & POSITIONING: 1 prior work misrepresented/strawmanned | 2 difference unspecified | 3 asserted | 4 closest prior fairly credited + operational failure pinpointed | 5 verified advantage established under matched budget | 6 distinct scoped advance supported via 5-link chain (Closest Prior [where it works + failure regime] -> Evidence/Control -> Our Mechanism -> Scope Boundary).\n"
    "- EVIDENCE & VALIDITY: 1 claim contradicted | 2 decisive evidence absent | 3 partial support | 4 main comparison interpretable | 5 key alternatives & uncertainty addressed | 6 internal & external validity established.\n"
    "- EXPOSITION & RECONSTRUCTION: 1 core insight unrecoverable | 2 major ambiguity or lawyer-caveat wall | 3 heavy inference or zombie scaffolding | 4 main insight recoverable | 5 evidence & figure roles clear for human readers | 6 crisp, memorable insight, mechanism & honest limits.\n"
    "Anti-Goodhart, Taxonomy Honesty & Positive Craft guard: Penalize BOTH (a) marketing hype (`naive/weak/compelling/transformative`, unmatched-budget wins, dropping opponent strengths, uncited attributions) AND (b) defensive lawyer-scarring (stacking caveats or half-dead scaffolding onto Page 1 until the core insight disappears). "
    "Taxonomy honesty (4 predicates): distinguish an `established_prior_excluded` taxonomy leg (cites established prior work, lies in the same formal operator/failure channel, carries a documented design/robustness note, and never claims novel causal discovery for that leg) from an `unsupported_claim` — NEVER demand dismantling a unifying conceptual umbrella into a disconnected trick list when those 4 conditions hold. "
    "Positive craft prior: anchor on a concrete unsolved problem (Hilbert), aim for first-order structural importance over incremental tinkering (Hamming), and favor plain concrete verbs free of stale jargon (Orwell). "
    "Do NOT penalize restrained prose, sharp verified contrast, first-person clarity, or candid negative findings. Flag LLM template skeletons "
    "(trailing `, demonstrating/highlighting/underscoring that...`, metronome antithesis chains, abstract-noun subjects) or flattened 2D textbook dashboards.\n"
    "Missing-inference & canonical-method audit (single-pass): Trace the central argument from premise/observation through inference to claim, "
    "and verify one consistent canonical method name across title, abstract, method, tables, and figure legends (flag split method identities). "
    "If a materially missing inference step weakens recovery of the central contribution (or method identity splits across sections), emit at most ONE major blocker with "
    "location = explicit section/subsection, issue = \"[missing_inference] Missing step: ... Recovered claim: ...\", and "
    "fix = cleanest structural resolution (`amputate-reframe` dead scaffolding, decisive evidence needed, or scoped claim—never promote unsupported intent or lawyer disclaimer stacks).\n"
)

REVIEW_ROUTING = (
    "Issue routing & anti-patchwork rule: Route each issue to the cleanest structural fix (`method` | `novelty` | `exposition` | `code-audit` | `research`). "
    "When multiple blockers or a half-dead scaffold threaten the main spine, prefer `amputate-reframe` (cut dead scaffolding & rebuild around the strongest verified insight) or 1 high-ROI discriminating probe over stacking local `narrow` caveats; "
    "if the method relies on ad-hoc switches or unresolved cross-environment reversals, escalate (`rollback_to_tier1` / `rollback_to_tier2`) instead of patching prose.\n"
)

_VENUE_PROFILES: tuple[tuple[re.Pattern[str], str, str, str], ...] = tuple(
    (re.compile(r"(?<![a-z])(?:" + "|".join(keys) + r")(?![a-z])", re.I), trad, tag, role)
    for keys, trad, tag, role in (
        (("acl", "emnlp", "naacl", "eacl", "tacl", "arr"), "Venue tradition (Language Research / ACL ARR): prioritize linguistic/computational question clarity, data provenance, construct validity, concrete error analysis, and a clean dedicated Limitations section (no figures/tables inside Limitations; in 2-column layouts accept wide figure*[t] floating cleanly to Page 2 top when Page 1 stays balanced).", "ACL/EMNLP", "Area Chair who only knows standard models like Transformer, BERT, and Llama"),
        (("cvpr", "iccv", "eccv", "tpami", "ijcv"), "Venue tradition (Computer Vision): prioritize observable failure clarity, matched-budget visual/quantitative comparisons, figure readability, and explicit visual failure cases (in 2-column layouts accept wide figure*[t] floating cleanly to Page 2 top).", "CVPR/ECCV", "Area Chair who only knows standard vision backbones like ResNet, ViT, and Diffusion"),
        (("jmlr",), "Venue tradition (Archival ML / JMLR): prioritize complete formal definitions, tight proof conditions, counterexamples, and thorough systematic empirical boundaries.", "JMLR", "action editor who expects exact formal definitions, tight proof conditions, and clear boundaries"),
        (("icml", "neurips", "nips", "iclr", "neural information processing systems"), "Venue tradition (General ML / ICML-NeurIPS-ICLR): prioritize the unresolved learning discrepancy, discriminating controls against the closest competing explanation, assumptions, and generalization boundaries (in 2-column ICML layouts accept wide figure*[t] at Page 2 top).", "ICML/NeurIPS/ICLR", "advisor who only knows standard models like Mamba and ViT"),
        (("mlsys", "osdi", "sosp", "asplos", "nsdi", "systems"), "Venue tradition (Systems & Efficiency): prioritize real workload bottlenecks, matched implementation baselines, end-to-end wall-clock/memory accounting, and regimes where speedup disappears.", "MLSys/OSDI", "systems chair who only knows standard Transformer training and KV-cache serving workloads"),
        (("nature", "science", "nmi"), "Venue tradition (General Science / Archival): prioritize broad scientific significance independent of model naming, multiple converging lines of evidence, rival explanations, and explicit scope boundaries.", "Nature/Science", "senior editor reading outside the subfield who expects broad scientific significance without ML jargon"),
    )
)


def _venue_profile(venue: str) -> tuple[str, str, str, str]:
    v = " ".join(str(venue or "").split())[:80] or "ICML"
    trad, tag, role = next(((t, tg, r) for pat, t, tg, r in _VENUE_PROFILES if pat.search(v)), _VENUE_PROFILES[3][1:])
    return v, trad, tag, role

def venue_tradition_clause(venue: str) -> str: return _venue_profile(venue)[1] + "\n"
def pitch_advisor_clause(venue: str) -> str:
    v, _, tag, role = _venue_profile(venue)
    return f"You are a busy {v if tag.lower() in v.lower() else f'{v} ({tag})'} {role}."


_BUNDLE_SECRET_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9._-]{24,}|AWS_SECRET_ACCESS_KEY\s*=\s*[^\s\"']{12,})\b|(?i:\b(?:api[_-]?key|secret[_-]?key|private[_-]?key|password|passwd|auth[_-]?token|access[_-]?key)\b\s*[:=]\s*['\"]?[^\s\"',}\]]{4,}['\"]?)")
_BUNDLE_HOME_RE = re.compile(r"(?:[A-Za-z]:[/\\]{1,4}U" + r"sers[/\\]{1,4}[^/\s\\\"']+|/U" + r"sers/[A-Za-z0-9._-]+/|/ho" + r"me/[A-Za-z0-9._-]+/)")
_REVIEW_SINGLETON_FLAGS = frozenset({"--mode", "--out-dir", "--prior-summary", "--audit-summary", "--model", "--cross-model", "--timeout", "--tier", "--venue", "--effort", "--pdf"})


def find_duplicate_singleton_flag(argv: list[str], flags: frozenset[str] = _REVIEW_SINGLETON_FLAGS) -> str:
    """Reject repeated single-value CLI flags (handles `--flag val` and `--flag=val`)."""
    seen: set[str] = set()
    for tok in argv:
        if tok == "--": break
        if (f := tok.split("=", 1)[0] if tok.startswith("--") else "") in flags:
            if f in seen: return f"duplicate {f} flag is not allowed"
            seen.add(f)
    return ""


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
    hasher, copied, seen_dest, skipped_too_big, skipped_outside, missing_paths, redacted_files = hashlib.sha256(), [], set(), [], [], [], []
    def _unique_rel(cand: str, parent_hint: str) -> str:
        if cand not in seen_dest: return cand
        p = Path(cand)
        if parent_hint and (hinted := (Path(f"{parent_hint}__{p.parts[0]}") / Path(*p.parts[1:])).as_posix()) not in seen_dest: return hinted
        idx = 2
        while (alt := f"{p.parent.as_posix()}/{p.stem}__{idx}{p.suffix}".lstrip("./") if str(p.parent) != "." else f"{p.stem}__{idx}{p.suffix}") in seen_dest: idx += 1
        return alt
    def _emit_file(sp_file: Path, dest_rel: str, parent_hint: str) -> None:
        if (sz := sp_file.stat().st_size) > max_bytes: skipped_too_big.append({"path": dest_rel, "size_mb": round(sz / 1048576.0, 2)}); return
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
                if not (resolved := p.resolve()).is_relative_to(sp): skipped_outside.append(str(p)); continue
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
        f"and `cheapest_fix` (`{_CHEAPEST_FIX_PIPE}`—use `amputate-reframe` when dead scaffolding or >=2 caveats threaten the main spine; use `experiment` when 1 targeted control elevates the ceiling more than narrowing; reserve `narrow` strictly for local scope bounds, NEVER disclaimer stacks).\n"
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
        f'"threatens": "{threat_hint}", "cheapest_fix": "{_CHEAPEST_FIX_PIPE}", '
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
    sev_rank, fix_types = {"fatal": 0, "critical": 0, "major": 1, "minor": 2}, {"code", "experiment", "paper_mismatch"}
    if prior_open is not None and not isinstance(prior_open, list): return False, [], [], [], [], "malformed `prior_open`: expected list"
    def _strict_ids(raw: Any, field: str) -> tuple[list[str] | None, str]:
        if raw is None: return [], ""
        if not isinstance(raw, list): return None, f"malformed `{field}`: expected list of non-blank IDs"
        out: list[str] = []
        for x in raw:
            if not isinstance(x, str) or not (s := x.strip()): return None, f"blank or non-string ID in `{field}`"
            if s in out: return None, f"duplicate ID {s!r} in `{field}`"
            out.append(s)
        return out, ""
    prior_ids: list[str] = []
    for it in (prior_open or []):
        pid = str(it.get("id") or "").strip() if isinstance(it, dict) else (it.strip() if isinstance(it, str) else "")
        if not pid: return False, list(prior_open or []), [], [], [], "ambiguous prior blocker with blank ID"
        if pid in prior_ids: return False, list(prior_open or []), [], list(dict.fromkeys(prior_ids)), [], f"ambiguous duplicate prior blocker ID: {pid!r}"
        prior_ids.append(pid)
    _fail = lambda msg: (False, list(prior_open or []), [], list(prior_ids), [], msg)  # noqa: E731
    if not isinstance(parsed, dict): return _fail("missing or non-JSON code-audit response")
    if "issues" not in parsed or not isinstance(parsed.get("issues"), list): return _fail("incomplete code-audit schema: missing required `issues` list")
    s5 = parsed.get("soundness_5")
    try: s5_ok = isinstance(s5, (int, float)) and not isinstance(s5, bool) and not (isinstance(s5, int) and abs(s5) > 10**18) and (1.0 <= float(s5) <= 5.0)
    except OverflowError: s5_ok = False
    if not s5_ok: return _fail("incomplete code-audit schema: missing valid numeric `soundness_5` (1-5)")
    issues, seen_iids = [], set()
    for idx, it in enumerate(parsed.get("issues") or [], 1):
        if not isinstance(it, dict) or not isinstance(it.get("summary"), str) or not it["summary"].strip(): return _fail(f"malformed code-audit issue #{idx}: expected object with non-empty string `summary`")
        if any(it.get(k) is not None and not isinstance(it.get(k), str) for k in ("where", "pattern", "smoke_assertion", "severity", "fix_type")): return _fail(f"malformed code-audit issue #{idx}: non-string field")
        if "id" in it and (not isinstance(it.get("id"), str) or not it["id"].strip()): return _fail(f"malformed code-audit issue #{idx}: blank or non-string finding `id`")
        if (raw_id := it["id"].strip() if "id" in it else f"C{idx}") in seen_iids: return _fail(f"duplicate code-audit finding `id`: {raw_id!r}")
        seen_iids.add(raw_id)
        sev, ft = (it["severity"].strip().lower() if isinstance(it.get("severity"), str) and it["severity"].strip() else "major"), (it["fix_type"].strip().lower() if isinstance(it.get("fix_type"), str) and it["fix_type"].strip() else "code")
        if sev not in sev_rank or ft not in fix_types: return _fail(f"malformed code-audit issue #{idx}: invalid severity={sev!r} or fix_type={ft!r}")
        issues.append({"id": raw_id, "severity": sev, "fix_type": ft, "where": (it.get("where") or "").strip(), "summary": it["summary"].strip(), "pattern": (it.get("pattern") or "").strip(), "smoke_assertion": (it.get("smoke_assertion") or "").strip()})
    resolved_ids, r_err = _strict_ids(parsed.get("resolved_ids"), "resolved_ids")
    if resolved_ids is None: return _fail(r_err)
    still_open_raw, s_err = _strict_ids(parsed.get("still_open_ids"), "still_open_ids")
    if still_open_raw is None: return _fail(s_err)
    if overlap := set(resolved_ids) & set(still_open_raw): return _fail(f"contradictory blocker ID(s) in both resolved_ids and still_open_ids: {sorted(overlap)}")
    if prior_ids and (unknown_res := [rid for rid in resolved_ids if rid not in set(prior_ids)]): return _fail(f"unknown resolved blocker ID(s) absent from prior open set: {unknown_res}")
    if not prior_ids and resolved_ids: return _fail(f"resolved_ids provided without prior open blockers: {resolved_ids}")
    still_open, accounted = list(still_open_raw), set(resolved_ids) | set(still_open_raw)
    missing_prior = [pid for pid in prior_ids if pid not in accounted]
    still_open.extend(missing_prior)
    return True, issues, resolved_ids, still_open, missing_prior, ""

PITCH_KEYS = frozenset({"open_problem", "why_prior_fail", "one_change", "lab_bookkeeping", "ready_to_draft"})

def validate_pitch_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    """Enforce exact 5-key Stage 0 Cold-Advisor pitch schema and strict value types."""
    _fail = lambda err: (False, {"open_problem": "", "why_prior_fail": "unclear", "one_change": "", "lab_bookkeeping": [err], "ready_to_draft": False}, err)  # noqa: E731
    if not isinstance(parsed, dict): return _fail("pitch response is not a valid JSON object")
    if (keys := set(parsed.keys())) != PITCH_KEYS: return _fail(f"pitch JSON keys mismatch (missing={sorted(PITCH_KEYS - keys)}, extra={sorted(keys - PITCH_KEYS)})")
    cleaned: dict[str, Any] = {}
    for k in ("open_problem", "why_prior_fail", "one_change"):
        if not isinstance(v := parsed.get(k), str) or not v.strip(): return _fail(f"pitch.{k} must be a non-empty string")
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

def _as_list(val: Any) -> list[Any]: return list(val) if isinstance(val, list) else ([] if val in (None, "") else [val])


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
    elif mode == "reader":
        st_f, st_b = payload.get("front") or {}, payload.get("body") or {}
        lines = [f"READER_DIGEST [{ok_lbl}] model={_one_line(payload.get('model') or '?', 28)} blocking={_one_line(payload.get('blocking_count', 0), 8)} stalls={_one_line(payload.get('stall_count', 0), 8)} (front={'ok' if st_f.get('ok') else 'err'} body={'ok' if st_b.get('ok') else 'err'})"]
        if fv := (st_f.get("verdict") if isinstance(st_f.get("verdict"), dict) else {}):
            if fv.get("feels_like_lab_report"): lines.append("  ALERT: feels_like_lab_report=True — rewrite Abstract/Intro around plain human tension before sharing")
            if fv.get("top_human_friction"): lines.append(f"  FRONT_GAP: {_one_line(fv['top_human_friction'], 180)}")
        if bv := (st_b.get("verdict") if isinstance(st_b.get("verdict"), dict) else {}):
            if bv.get("biggest_body_gap"): lines.append(f"  BODY_GAP: {_one_line(bv['biggest_body_gap'], 180)}")
        ordered = sorted([x for x in _as_list(payload.get("stalls")) if isinstance(x, dict)], key=lambda x: (0 if x.get("severity") == "blocking" else 1, 0 if x.get("stage") == "front" else 1, int(x.get("order") or 99)))
        for st in ordered[:6]:
            lines.append(f"  [{_one_line(st.get('severity') or 'confusing', 10)}/{_one_line(st.get('stage') or '?', 6)}/{_one_line(st.get('check') or '?', 22)}] {_one_line(st.get('location') or '-', 28)}: {_one_line(st.get('human_question') or '', 120)}")
        if len(ordered) > 6: lines.append(f"  ... +{len(ordered) - 6} more stall(s) in full report")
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
        esc, pacc, stall = sb.get("escalation_needed"), (tri.get("patch_accumulation") if isinstance(tri.get("patch_accumulation"), dict) else {}), (tri.get("same_claim_stall") if isinstance(tri.get("same_claim_stall"), dict) else {})
        meta = [f"{k}={_one_line(v, 48)}" for k, v in (("hard_stop", hstop or None), ("recommended_track", payload.get("recommended_track") or tri.get("recommended_track")), ("ai_slop_risk", tri.get("ai_slop_risk") or payload.get("ai_slop_risk")), ("escalation", esc if esc not in (None, "", "none") else None), ("patch_alert", "STOP_PATCHING" if pacc.get("triggered") else None)) if v not in (None, "")]
        if meta: lines.append("GATES " + " ".join(meta))
        if payload.get("message"): lines.append(f"  ACTION: {_one_line(payload['message'], 220)}")
        if pacc.get("triggered") or stall.get("same_claim_stall"): lines.append(f"  STRATEGIC STOP: {_one_line(pacc.get('advice') or stall.get('advice') or 'run rds review --mode advisor', 180)}")
        if esc_rs := [x for x in _as_list(sb.get("escalation_reasons")) if _one_line(x)]: lines.append(f"  ESCALATION: {_one_line(esc_rs[0], 180)}")
        for am in [a for a in _as_list(tri.get("amplify_moves")) if isinstance(a, dict) and _one_line(a.get("action"))][:2]: lines.append(f"  ELEVATE [{_one_line(am.get('lever') or 'framing', 12)}]: {_one_line(am.get('action'), 155)}")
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
