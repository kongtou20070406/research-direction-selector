"""Clinical blind-review rubric constants & venue calibration (0 LLM tokens).

Pure-constant helper module imported by `review_triage_lib.py` and `review_panel.py`.
"""

from __future__ import annotations

import hashlib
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
    "Deterministic-scorecard precedence & non-contradiction: "
    + THREE_TIER_EVIDENCE_ROUTING
    + "Verified deterministic script findings (when supplied in the audit summary or confirmed by repo checks) "
    + "take precedence: NEVER contradict verified deterministic findings, NEVER tell authors to stuff SD/min/CI chains, "
    + "hardware specs, or secondary decimals back into main prose when they belong in tables/appendix, "
    + "and enforce whole-repo consistency across all sections, tables, figures, and appendices.\n"
)


_AUDIT_SUM_COMPACT_HDR = (
    "DETERMINISTIC FULL-REPO AUDIT SUMMARY (verified 0-token ground truth; "
    "do NOT contradict verified deterministic findings or ask authors to move secondary decimals/SD/CI back into main prose):\n"
)


def _compact_audit_json(raw: str) -> str:
    if not raw.startswith("{"):
        return raw
    try:
        obj = json.loads(raw)
    except ValueError:
        return raw
    if not (isinstance(obj, dict) and isinstance(obj.get("dimensions"), dict)):
        return raw
    root_name = Path(str(obj.get("paper_root", ""))).name
    hdr = f"status={obj.get('overall_status', '?')} venue={obj.get('venue', '?')} root={root_name} deduped={len(obj.get('conflicts_deduped') or [])}"
    lines = [hdr]
    for dim, info in obj["dimensions"].items():
        if isinstance(info, dict):
            codes = ",".join((info.get("codes") or [])[:6])
            lines.append(f"- {dim}: {info.get('status', '?')} (E={info.get('errors', 0)}, W={info.get('warnings', 0)}){f' [{codes}]' if codes else ''}")
    return "\n".join(lines)


def format_audit_summary_block(
    audit_summary: str | Path | dict[str, Any] | None, *, max_chars: int = 1_500, compact_header: bool = False
) -> str:
    """Format an optional compact deterministic full-repo audit summary block for simulated reviewers."""
    if not audit_summary:
        return ""
    txt = json.dumps(audit_summary, ensure_ascii=False, separators=(",", ":")) if isinstance(audit_summary, dict) else str(audit_summary).strip()
    if not txt:
        return ""
    if compact_header:
        if txt.startswith(_AUDIT_SUM_COMPACT_HDR):
            return txt[:max_chars].rstrip()
        if isinstance(audit_summary, Path) or (len(txt) < 400 and "\n" not in txt and Path(txt).is_file()):
            try:
                txt = Path(txt).read_text(encoding="utf-8-sig", errors="replace").strip()
            except OSError:
                return ""
            if txt.startswith(_AUDIT_SUM_COMPACT_HDR):
                return txt[:max_chars].rstrip()
        txt = _compact_audit_json(txt)
        return (_AUDIT_SUM_COMPACT_HDR + txt[: max(0, max_chars - len(_AUDIT_SUM_COMPACT_HDR))]).rstrip()
    clipped = txt[:max_chars].rstrip() + ("…" if len(txt) > max_chars else "")
    return f"--- DETERMINISTIC FULL-REPO AUDIT SUMMARY (PRECEDENCE; DO NOT CONTRADICT) ---\n{clipped}\n--- END AUDIT SUMMARY ---\n"


EVIDENCE_PLACEMENT_CONSTITUTION = (
    "Evidence placement & voice constitution: Every claim must be supported; every number must earn its place in the prose. "
    "Require a clean single-paragraph 4-beat Abstract targeting 130-190 words (<=200w ceiling across both 1-column and 2-column venues, "
    "4-6 sentences, max sentence <=42w, <=1,920 arXiv chars; Problem -> Causal Motivation explaining why prior work fails -> "
    "Top-Level Mechanism -> Compact Results <=25-30% of words, 0-3 numbers). "
    "NEVER ask authors to expand an Abstract past 190 words or stuff parenthetical sub-extensions (`(including ...)`, `(alongside ...)`), "
    "regularity caveats, or secondary ablations into the Abstract; route those to §1/Setup/Method/Remark. "
    "Do NOT penalize an Abstract for having 0-2 empirical numbers when Tables/Results carry full measurements, "
    "and do NOT force Conclusion to replay Abstract numbers. "
    "Penalize result-ledger or mini-rebuttal abstracts (dumping ablation controls, paired-interval caveats, seed/recipe disclaimers, "
    "or GPU/kernel specs into the Abstract), prose reciting table rows cell-by-cell, premature Page-1 caveats, "
    "performative blog/lecture register ('Let us pause', 'Here is the catch', 'You might think... But', staged Q&A), "
    "and unsupported simplifications that hide reversals or drop scope bounds from the manuscript. "
    "Route each fix to its proper `destination` "
    "(`abstract|introduction|method|setup|results|table|limitations|conclusion|appendix|in_place|track1_method`) "
    "rather than piling qualifiers onto Page 1.\n"
)

COMPARE_EVIDENCE_PRESERVATION = (
    "Evidence-placement tie-break: When verified claims, scope bounds, and real negative results are preserved across the full manuscript, "
    "prefer the draft with sharper closest-prior failure contrast, clearer 1-sentence core insight, clean 4-beat Abstract flow, "
    "and restrained human-readable academic voice over lawyer-caveat hedging, redundant table recitations, or Page-1 scorecards. "
    "Amputating dead scaffolding, cutting defensive disclaimer clutter, or relocating secondary controls/CIs/specs OUT of Page 1 "
    "into Experiments/Tables/Limitations is proper elevation—NEVER flag it as `soundness_regression_in`. "
    "Flag `soundness_regression_in` ONLY for factual contradictions, unmatched-budget claims, or dropping a real failure regime, "
    "baseline win, cross-zero CI, or required precondition. Flag `contribution_dilution_in` when incremental caveat-patching dulls "
    "why prior work fails or blurs the verified core insight.\n"
)

EXPOSITION_ISSUES = frozenset(
    {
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
    }
)
from review_format_lib import (  # noqa: E402
    DESTINATION_ENUM,
    _DEST_ALIASES,
    _as_list,
    _one_line,
    format_review_compact,
    norm_destination,
)


CHEAPEST_FIX_ORDER = (
    "amputate-reframe",
    "change-premise",
    "narrow",
    "delete",
    "reword-definition",
    "reaggregate",
    "experiment",
)
CHEAPEST_FIX_ENUM = frozenset(CHEAPEST_FIX_ORDER)
_CHEAPEST_FIX_PIPE = "|".join(CHEAPEST_FIX_ORDER)


REVIEW_RUBRIC = (
    "Five-dimension human-reader & clinical anchors (1-6 independently; mark NA if required material is inaccessible; "
    "never average away a contradiction or missing decisive control):\n"
    "- QUESTION & STRUCTURAL TENSION: 1 absent | 2 topic only | 3 gap asserted | "
    "4 closest prior named (where it works + exact failure regime) | "
    "5 competing expectations + concrete failure evidence | 6 sharp causal tension a human reader immediately cares about.\n"
    "- MECHANISM & FIDELITY: 1 contradictory | 2 operation unspecified | 3 incomplete | 4 computation reproducible | "
    "5 mechanism links 1-to-1 to the diagnosed failure | 6 derivation, implementation & core insight agree.\n"
    "- NOVELTY & POSITIONING: 1 prior work misrepresented/strawmanned | 2 difference unspecified | 3 asserted | "
    "4 closest prior fairly credited + operational failure pinpointed | 5 verified advantage established under matched budget | "
    "6 distinct scoped advance supported via 5-link chain (Closest Prior [where it works + failure regime] -> "
    "Evidence/Control -> Our Mechanism -> Scope Boundary).\n"
    "- EVIDENCE & VALIDITY: 1 claim contradicted | 2 decisive evidence absent | 3 partial support | "
    "4 main comparison interpretable | 5 key alternatives & uncertainty addressed | 6 internal & external validity established.\n"
    "- EXPOSITION & RECONSTRUCTION: 1 core insight unrecoverable | 2 major ambiguity or lawyer-caveat wall | "
    "3 heavy inference or zombie scaffolding | 4 main insight recoverable | 5 evidence & figure roles clear for human readers | "
    "6 crisp, memorable insight, mechanism & honest limits.\n"
    "Anti-Goodhart, Taxonomy Honesty & Positive Craft guard: Penalize BOTH (a) marketing hype "
    "(`naive/weak/compelling/transformative`, unmatched-budget wins, dropping opponent strengths, uncited attributions) AND "
    "(b) defensive lawyer-scarring (stacking caveats or half-dead scaffolding onto Page 1 until the core insight disappears). "
    "Taxonomy honesty (4 predicates): distinguish an `established_prior_excluded` taxonomy leg (cites established prior work, "
    "lies in the same formal operator/failure channel, carries a documented design/robustness note, and never claims novel causal "
    "discovery for that leg) from an `unsupported_claim` — NEVER demand dismantling a unifying conceptual umbrella into a "
    "disconnected trick list when those 4 conditions hold. "
    "Positive craft prior: anchor on a concrete unsolved problem (Hilbert), aim for first-order structural importance over "
    "incremental tinkering (Hamming), and favor plain concrete verbs free of stale jargon (Orwell). "
    "Do NOT penalize restrained prose, sharp verified contrast, first-person clarity, or candid negative findings. "
    "Flag LLM template skeletons (trailing `, demonstrating/highlighting/underscoring that...`, metronome antithesis chains, "
    "abstract-noun subjects) or flattened 2D textbook dashboards.\n"
    "Missing-inference & canonical-method audit (single-pass): Trace the central argument from premise/observation through "
    "inference to claim, and verify one consistent canonical method name across title, abstract, method, tables, and figure legends "
    "(flag split method identities). If a materially missing inference step weakens recovery of the central contribution "
    "(or method identity splits across sections), emit at most ONE major blocker with location = explicit section/subsection, "
    'issue = "[missing_inference] Missing step: ... Recovered claim: ...", and fix = cleanest structural resolution '
    "(`amputate-reframe` dead scaffolding, decisive evidence needed, or scoped claim—never promote unsupported intent or "
    "lawyer disclaimer stacks).\n"
)

REVIEW_ROUTING = (
    "Issue routing & anti-edge-erosion rule: Route each issue to the cleanest structural fix "
    "(`method` | `novelty` | `exposition` | `code-audit` | `research`). "
    "NEVER instruct authors to stuff technical regularity constants (`for fixed positive (W,A,B)`), Lipschitz/measurability "
    "boilerplate, or defensive caveats into the Abstract, Section 1, or main Theorem headline, and NEVER demand renaming the "
    "conclusion into an apology `Scope Boundaries` list (route regularity bounds to `Standing Setup` or a trailing `Remark`/`Appendix`, "
    "keep sharp separations as standalone single-claim propositions rather than `(3)(b)(iii)` sub-items, and close with "
    "`Concluding Remarks and Open Problems`). When a mathematical or experimental boundary forces clunky qualifiers, prefer "
    "elevating the proof/method (e.g. a 4-line identity in `method_upgrade_ideas`, `amputate-reframe`, or 1 discriminating probe) "
    "over local `narrow` hedging; if the method relies on ad-hoc switches, escalate (`rollback_to_tier1` / `rollback_to_tier2`).\n"
)

_RAW_VENUE_PROFILES: tuple[tuple[tuple[str, ...], str, str, str], ...] = (
    (
        ("acl", "emnlp", "naacl", "eacl", "tacl", "arr"),
        (
            "Venue tradition (Language Research / ACL ARR): prioritize linguistic/computational question clarity, "
            "data provenance, construct validity, concrete error analysis, and a clean dedicated Limitations section "
            "(no figures/tables inside Limitations; in 2-column layouts accept wide figure*[t] floating cleanly to Page 2 "
            "top when Page 1 stays balanced)."
        ),
        "ACL/EMNLP",
        "Area Chair who only knows standard models like Transformer, BERT, and Llama",
    ),
    (
        ("cvpr", "iccv", "eccv", "tpami", "ijcv"),
        (
            "Venue tradition (Computer Vision): prioritize observable failure clarity, matched-budget visual/quantitative "
            "comparisons, figure readability, and explicit visual failure cases (in 2-column layouts accept wide figure*[t] "
            "floating cleanly to Page 2 top)."
        ),
        "CVPR/ECCV",
        "Area Chair who only knows standard vision backbones like ResNet, ViT, and Diffusion",
    ),
    (
        ("jmlr",),
        (
            "Venue tradition (Archival ML / JMLR): prioritize complete formal definitions, tight proof conditions, "
            "counterexamples, and thorough systematic empirical boundaries."
        ),
        "JMLR",
        "action editor who expects exact formal definitions, tight proof conditions, and clear boundaries",
    ),
    (
        ("icml", "neurips", "nips", "iclr", "neural information processing systems"),
        (
            "Venue tradition (General ML / ICML-NeurIPS-ICLR): prioritize the unresolved learning discrepancy, "
            "discriminating controls against the closest competing explanation, assumptions, and generalization boundaries "
            "(in 2-column ICML layouts accept wide figure*[t] at Page 2 top)."
        ),
        "ICML/NeurIPS/ICLR",
        "advisor who only knows standard models like Mamba and ViT",
    ),
    (
        ("mlsys", "osdi", "sosp", "asplos", "nsdi", "systems"),
        (
            "Venue tradition (Systems & Efficiency): prioritize real workload bottlenecks, matched implementation baselines, "
            "end-to-end wall-clock/memory accounting, and regimes where speedup disappears."
        ),
        "MLSys/OSDI",
        "systems chair who only knows standard Transformer training and KV-cache serving workloads",
    ),
    (
        ("nature", "science", "nmi"),
        (
            "Venue tradition (General Science / Archival): prioritize broad scientific significance independent of model "
            "naming, multiple converging lines of evidence, rival explanations, and explicit scope boundaries."
        ),
        "Nature/Science",
        "senior editor reading outside the subfield who expects broad scientific significance without ML jargon",
    ),
)

_VENUE_PROFILES: tuple[tuple[re.Pattern[str], str, str, str], ...] = tuple(
    (re.compile(r"(?<![a-z])(?:" + "|".join(keys) + r")(?![a-z])", re.I), trad, tag, role)
    for keys, trad, tag, role in _RAW_VENUE_PROFILES
)


def _venue_profile(venue: str) -> tuple[str, str, str, str]:
    v = " ".join(str(venue or "").split())[:80] or "ICML"
    trad, tag, role = next(
        ((t, tg, r) for pat, t, tg, r in _VENUE_PROFILES if pat.search(v)),
        _VENUE_PROFILES[3][1:],
    )
    return v, trad, tag, role


def venue_tradition_clause(venue: str) -> str:
    return _venue_profile(venue)[1] + "\n"


def pitch_advisor_clause(venue: str) -> str:
    v, _, tag, role = _venue_profile(venue)
    label = v if tag.lower() in v.lower() else f"{v} ({tag})"
    return f"You are a busy {label} {role}."


_BUNDLE_SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}"
    r"|Bearer\s+[A-Za-z0-9._-]{24,}|AWS_SECRET_ACCESS_KEY\s*=\s*[^\s\"']{12,})\b"
    r"|(?i:\b(?:api[_-]?key|secret[_-]?key|private[_-]?key|password|passwd|auth[_-]?token|access[_-]?key)\b"
    r"\s*[:=]\s*['\"]?[^\s\"',}\]]{4,}['\"]?)"
)
_BUNDLE_HOME_RE = re.compile(
    r"(?:[A-Za-z]:[/\\]{1,4}U"
    + r"sers[/\\]{1,4}[^/\s\\\"']+|/U"
    + r"sers/[A-Za-z0-9._-]+/|/ho"
    + r"me/[A-Za-z0-9._-]+/)"
)
_REVIEW_SINGLETON_FLAGS = frozenset(
    {
        "--mode",
        "--out-dir",
        "--prior-summary",
        "--audit-summary",
        "--model",
        "--cross-model",
        "--timeout",
        "--idle-timeout",
        "--tier",
        "--venue",
        "--effort",
        "--pdf",
    }
)


def find_duplicate_singleton_flag(
    argv: list[str], flags: frozenset[str] = _REVIEW_SINGLETON_FLAGS
) -> str:
    """Reject repeated single-value CLI flags (handles `--flag val` and `--flag=val`)."""
    seen: set[str] = set()
    for tok in argv:
        if tok == "--":
            break
        flag = tok.split("=", 1)[0] if tok.startswith("--") else ""
        if flag in flags:
            if flag in seen:
                return f"duplicate {flag} flag is not allowed"
            seen.add(flag)
    return ""


def scrub_bundle_bytes(raw: bytes) -> tuple[bytes, int]:
    """Redact API tokens and local user-home paths from UTF-8 text before staging into an isolated audit bundle."""
    try:
        txt = raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw, 0
    txt, n1 = _BUNDLE_SECRET_RE.subn("<REDACTED_SECRET>", txt)
    txt, n2 = _BUNDLE_HOME_RE.subn("<REDACTED_HOME>/", txt)
    if n1 + n2:
        return txt.encode("utf-8"), n1 + n2
    return raw, 0


def stage_code_files(
    code_paths: list[Path],
    code_root: Path,
    *,
    skip_dirs: frozenset[str],
    exts: frozenset[str],
    max_bytes: int,
) -> dict[str, Any]:
    """Copy code files into an isolated bundle with collision-free paths, symlink containment, and secret scrubbing."""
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
        if parent_hint:
            hinted = (Path(f"{parent_hint}__{p.parts[0]}") / Path(*p.parts[1:])).as_posix()
            if hinted not in seen_dest:
                return hinted
        idx = 2
        while True:
            if str(p.parent) != ".":
                alt = f"{p.parent.as_posix()}/{p.stem}__{idx}{p.suffix}".lstrip("./")
            else:
                alt = f"{p.stem}__{idx}{p.suffix}"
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
        needs_unique = any(c.startswith(sp.name + "/") for c in seen_dest)
        root_label = _unique_rel(sp.name, sp.parent.name) if needs_unique else sp.name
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


def archetype_rubric_clause(arch: str, *, mode: str = "review") -> str:
    if arch == "method":
        return (
            "Archetype=method (Method-First Review): evaluate this manuscript as a Method paper. "
            "NEVER penalize it for lacking a coined 'empirical law' or 2-point metric counterexample; "
            "set `common_sense_counterexample` to `'none'` unless a claimed mathematical bound/invariance fails a concrete edge case. "
            "Use `big_discovery_one_liner` for the 1-sentence core technical mechanism & structural root cause solved, "
            "and set `patchwork_bloat_flag: true` ONLY if components do not trace 1-to-1 to the diagnosed failure. "
            "Check: (1) concrete prior structural failure (no strawman), "
            "(2) 1-to-1 causal alignment (`failure <-> component <-> ablation`), "
            "(3) matched-budget baselines & component ablations, "
            "(4) clinical scholarly tone (flag wooden checklist central questions and internal research slogan lecturing). "
            "In `amplify_moves`, help tighten structural alignment and elevate buried empirical wins.\n"
        )
    if arch == "discovery":
        return (
            "Archetype=discovery: verify the empirical phenomenon, operational measurement, "
            "rival-explanation control, and boundary conditions.\n"
        )
    return "Archetype=hybrid: verify both the diagnosed failure mechanism/control AND the 1-to-1 link to the proposed fix.\n"


def tier_rubric_clause(tier: str) -> str:
    t = (tier or "all").strip().lower()
    if t == "method":
        return (
            "Review Tier=method (Method & Scientific Soundness ONLY): evaluate strictly algorithmic unity "
            "(whether the method relies on ad-hoc per-regime switches or optional add-ons), causal attribution, "
            "matched-budget baselines, 1-to-1 ablations, failure regimes, and numerical consistency. "
            "IGNORE prose style, punctuation, caption length, and layout polish; score `score_6` and `subscores.method` "
            "strictly on methodological soundness.\n"
        )
    if t == "novelty":
        return (
            "Review Tier=novelty (Novelty, Positioning & Scope Structure ONLY): evaluate differentiation from the closest "
            "published work, clarity of the central technical advance without strawmanning, contribution salience, "
            "exhibit hierarchy (one question per table, pruning superseded legacy tasks), and buried high-value evidence. "
            "IGNORE sentence-level copyediting and minor layout polish; report overall `score_6` (1-6) and `subscores.novelty`. "
            "If structural analysis exposes an ununified method or missing decisive control, set `escalation_needed` to "
            "`rollback_to_tier1` with a concise `escalation_reason`.\n"
        )
    if t == "exposition":
        return (
            "Review Tier=exposition (Human Readability, Tables & Presentation + Method-Friction Diagnostic): evaluate plain scholarly prose, "
            "natural-language Method exposition (flag inline-math clutter, coined compound jargon, and stray monospace code tokens), "
            "3-layer abstraction discipline, separation of Main Results vs. Ablation tables, concise captions, visual clarity, "
            "AI-slop tells, and close-read precision (5+ combined cross-section close-read defects—symbols/indices, first-use "
            "grounding or coined headings, claim-exhibit mismatches, ghost claims/hidden confounders, or abstraction-layering "
            "leaks—aggregate into 1 major presentation blocker). Report overall `score_6` (1-6) and `subscores.exposition`. "
            "Do NOT prescribe new experiments as blocking prose rejections; instead, whenever a passage is hard to state cleanly "
            "because the underlying method, baseline gap, or mathematical object is patchwork or one level too low, record "
            "concrete fixes in `method_upgrade_ideas` and set `escalation_needed` to `rollback_to_tier2` or `rollback_to_tier1` "
            "with `escalation_reason`.\n"
        )
    return (
        "Review Tier=all (Full Separated Evaluation): score Method & Soundness (`subscores.method`), "
        "Novelty & Positioning (`subscores.novelty`), and Exposition & Readability (`subscores.exposition`) independently "
        "on 1-6 scales alongside overall `score_6`, keeping method defects, novelty gaps, and prose issues strictly separated. "
        "Set `escalation_needed` (`none|rollback_to_tier2|rollback_to_tier1`) if prose or framing defects stem from deeper "
        "structural or methodological flaws.\n"
    )


def build_tier_prompt_tail(
    tier: str,
    *,
    taste_header: str = "",
    focus: str = "",
    audit_summary: str | dict[str, Any] | None = None,
    deadline_freeze: bool = False,
) -> str:
    """Emit tier-scoped instructions and JSON schema, surfacing method/theory upgrades unless deadline-frozen."""
    t = (tier or "all").strip().lower()
    upgrade_rule = (
        "Deadline-freeze mode (`deadline_freeze=true`): keep the method and experiments frozen; restrict fixes to honest scope "
        "calibration, table/appendix routing, and prose clarity (leave `method_upgrade_ideas` empty).\n"
        if deadline_freeze
        else (
            "Open-research mode (NOT deadline-frozen): papers are only an expression outlet—treat writing friction as a diagnostic "
            "for the method and theory. Whenever a passage demands defensive caveats, exposes a lagging benchmark, packs ad-hoc "
            "switches, or forces a 3+ part bloated theorem, actively populate `method_upgrade_ideas` with concrete method "
            "simplifications, gap fixes, elevated mathematical objects, or <=5-min probes instead of defaulting to `narrow` prose.\n"
        )
    )
    mu_schema = (
        '"method_upgrade_ideas": [{"pain_in_paper": "...", '
        '"kind": "simplify_method|fix_gap|elevate_theory|five_min_probe", '
        '"suggestion": "...", "why_better_than_prose_patch": "...", "cost": "..."}], '
    )
    threat_hint = (
        "exact main claim invalidated (or close-read credibility for an aggregated 5+ close-read blocker)"
        if t in ("exposition", "all")
        else "exact main claim invalidated"
    )
    blocker_rule = (
        f"Blocker discipline (at most 5 major/fatal blockers): every critical/major blocker MUST name `threatens` ({threat_hint}), "
        "`destination` (`table|appendix|setup|limitations|abstract|introduction|method|results|conclusion|in_place|track1_method`"
        "—route multi-seed SD/min, paired CIs/p-values, and hardware/VRAM grids to `table` or `appendix`, NEVER prose), "
        "`search_quote` (exact verbatim Ctrl+F quote from manuscript—never rely on bare line numbers alone), "
        f"and `cheapest_fix` (`{_CHEAPEST_FIX_PIPE}`—use `amputate-reframe` when dead scaffolding or >=2 caveats threaten "
        "the main spine; use `experiment` when 1 targeted control elevates the ceiling more than narrowing; "
        "reserve `narrow` strictly for local scope bounds, NEVER disclaimer stacks).\n"
    )
    ai_slop_rule = (
        EVIDENCE_PLACEMENT_CONSTITUTION
        + "AI-slop & readability audit: inspect for LLM tells (delve/pivotal/seamlessly/paradigm shift, mechanical transitions, "
        "blog/lecture theatrics, pseudo-math inline `$...$` soup, raw monospace code identifiers, undefined internal lab/code "
        "codenames such as `Warm-Fixed`/`L8`/`CE 4.1`/`SoftmaxCoreBlock`, homemade coined metaphors or ad-hoc calligraphic taxonomy "
        "classes such as `\\mathcal{U}_0/\\mathcal{U}_{>0}/\\mathcal{U}_\\infty` renaming standard ML/dynamical-systems/control concepts, "
        "inverted theory order dumping 3+ part monolithic "
        "theorems before intuition/minimal object/proof sketch, mixed-purpose tables, "
        "result-ledger abstracts/conclusions, prose reciting tables—flag cell-by-cell prose table recitation as a `presentation` "
        "blocker, literal Chinese translations, dense caption walls) and report `ai_slop_risk` (`low|medium|high`) + concrete "
        "`ai_slop_tells` quotes. Close-read & layering aggregation: when 5+ combined cross-section close-read defects occur "
        "(summing undefined/overloaded symbols or index mismatches, ungrounded first-use terms or coined compound headings, "
        "claim-exhibit mismatches, ghost claims/hidden confounders, and abstraction-layering leaks such as premature equations/"
        "constants/scheduling in Abstract/Intro/Conclusion or rebuttal tone/appendix specs in Experiments), emit 1 `major` "
        "`presentation` blocker with `threatens=\"close-read credibility\"`, `destination=\"in_place\"`, and whole-paragraph "
        "rewrite guidance.\n"
    )
    det_clause = DETERMINISTIC_PRECEDENCE_CONTRACT + format_audit_summary_block(audit_summary)
    focus_line = f"Extra focus: {focus}\n" if focus else ""
    blocker_schema = (
        '"blockers": [{"severity": "fatal|major|minor", "kind": "evidence|presentation", '
        '"destination": "table|appendix|setup|limitations|abstract|introduction|method|results|conclusion|in_place|track1_method", '
        f'"threatens": "{threat_hint}", "cheapest_fix": "{_CHEAPEST_FIX_PIPE}", '
        '"cheapest_fix_why": "...", "location": "...", '
        '"search_quote": "exact verbatim Ctrl+F quote from manuscript", "issue": "...", "fix": "..."}], '
    )
    if t == "method":
        return (
            REVIEW_ROUTING
            + det_clause
            + upgrade_rule
            + blocker_rule
            + taste_header
            + focus_line
            + 'Return STRICT JSON only:\n{"score_6": 1-6, "subscores": {"method": 1-6}, "confidence": 1-5, '
            + '"claim_alignment": "supported|partial|overclaimed|undersold", "summary": "...", '
            + '"peak_contribution": "1-sentence sharpest verified contribution", '
            + '"big_discovery_one_liner": "1-sentence core technical mechanism/discovery", '
            + '"patchwork_bloat_flag": false, '
            + '"common_sense_counterexample": "minimal 2-point counterexample or \'none\'", '
            + '"strengths": [...], "weaknesses": [...], '
            + mu_schema
            + blocker_schema
            + '"sources_consulted": [...]}\n\n'
        )
    if t == "novelty":
        return (
            REVIEW_ROUTING
            + det_clause
            + upgrade_rule
            + "Flag both overclaiming AND timid underselling of verified wins; identify buried high-value evidence "
            + "and concrete amplification moves.\n"
            + blocker_rule
            + taste_header
            + focus_line
            + 'Return STRICT JSON only:\n{"score_6": 1-6, "subscores": {"novelty": 1-6}, "confidence": 1-5, '
            + '"claim_alignment": "supported|partial|overclaimed|undersold", "summary": "...", '
            + '"peak_contribution": "1-sentence sharpest verified contribution", '
            + '"big_discovery_one_liner": "1-sentence core technical mechanism/discovery", '
            + '"patchwork_bloat_flag": false, "escalation_needed": "none|rollback_to_tier1", '
            + '"escalation_reason": "empty if none; concrete method defect requiring rollback", '
            + '"strengths": [...], "weaknesses": [...], "buried_assets": [...], '
            + '"amplify_moves": [{"lever": "framing|exhibit|contrast|scope", "location": "...", '
            + '"action": "...", "why_5_to_6": "..."}], '
            + mu_schema
            + blocker_schema
            + '"sources_consulted": [...]}\n\n'
        )
    if t == "exposition":
        return (
            ai_slop_rule
            + REVIEW_ROUTING
            + det_clause
            + upgrade_rule
            + blocker_rule
            + taste_header
            + focus_line
            + 'Return STRICT JSON only:\n{"score_6": 1-6, "subscores": {"exposition": 1-6}, "confidence": 1-5, '
            + '"claim_alignment": "supported|partial|overclaimed|undersold", "summary": "...", '
            + '"ai_slop_risk": "low|medium|high", "ai_slop_tells": ["exact quote or layout tell"], '
            + '"escalation_needed": "none|rollback_to_tier2|rollback_to_tier1", '
            + '"escalation_reason": "empty if none; deeper framing/method root cause", '
            + '"strengths": [...], "weaknesses": [...], "buried_assets": [...], '
            + '"amplify_moves": [{"lever": "framing|exhibit|contrast|scope", "location": "...", '
            + '"action": "...", "why_5_to_6": "..."}], '
            + mu_schema
            + blocker_schema
            + '"sources_consulted": [...]}\n\n'
        )
    return (
        REVIEW_RUBRIC
        + REVIEW_ROUTING
        + det_clause
        + upgrade_rule
        + "Apply readable clinical precision: flag both hype/overclaiming AND timid underselling of verified wins; "
        + "identify buried high-value evidence and concrete 4/6->5-6/6 amplification moves grounded strictly in evidence.\n"
        + ai_slop_rule
        + blocker_rule
        + taste_header
        + focus_line
        + 'Return STRICT JSON only:\n{"score_6": 1-6, "subscores": {"method": 1-6, "novelty": 1-6, "exposition": 1-6, '
        + '"question_tension": 1-6, "evidence_validity": 1-6}, "confidence": 1-5, '
        + '"claim_alignment": "supported|partial|overclaimed|undersold", "summary": "...", '
        + '"peak_contribution": "1-sentence sharpest verified contribution", '
        + '"big_discovery_one_liner": "1-sentence stripped-down core mechanism/discovery '
        + '(flag patchwork_bloat_flag only if components are disconnected)", '
        + '"patchwork_bloat_flag": false, "common_sense_counterexample": "minimal 2-point counterexample or \'none\'", '
        + '"ai_slop_risk": "low|medium|high", '
        + '"ai_slop_tells": ["exact quote or caption/layout readability tell if medium/high"], '
        + '"escalation_needed": "none|rollback_to_tier2|rollback_to_tier1", '
        + '"escalation_reason": "empty if none; concrete root cause requiring author rollback", '
        + '"strengths": [...], "weaknesses": [...], "buried_assets": [...], '
        + '"amplify_moves": [{"lever": "framing|exhibit|contrast|scope", "location": "...", '
        + '"action": "...", "why_5_to_6": "..."}], '
        + mu_schema
        + blocker_schema
        + '"sources_consulted": [...]}\n\n'
    )


def build_code_audit_prompt(
    *,
    env_boundary: str = "",
    venue: str = "ICML",
    with_paper: bool = False,
    file_list: list[str] | None = None,
    skipped_too_big: list[dict] | None = None,
    prior_open_issues: list[dict] | None = None,
    diff_excerpt: str = "",
) -> str:
    files_preview = ", ".join((file_list or [])[:40])
    sk_list = ", ".join(f"{s['path']} ({s['size_mb']} MB)" for s in (skipped_too_big or [])[:15])
    skipped_clause = f"SKIPPED OVER-SIZE FILES (not in bundle; never assume clean): {sk_list}\n" if sk_list else ""
    if with_paper:
        paper_clause = (
            "\nAlso inspect `paper.tex` in the current directory and verify the code computes exactly what the paper "
            "defines (formulas, metric averaging axis/denominator, baseline budgets/settings, splits, seeds, CI calculation); "
            "report each mismatch with both code line and paper section.\n"
        )
    else:
        paper_clause = "\nNo paper is provided; evaluate whether the code and result files are scientifically trustworthy on their own.\n"

    if prior_open_issues is not None:
        prior_lines = (
            "\n".join(
                f"- [{it.get('id', f'C{i}')}] ({it.get('severity')}) {it.get('where')}: {it.get('summary')}"
                for i, it in enumerate(prior_open_issues, 1)
            )
            or "(none)"
        )
        diff_block = f"\nRecent diff excerpt:\n{diff_excerpt[:8000]}\n" if diff_excerpt else ""
        return (
            f"You are performing an INCREMENTAL CODE-AUDIT RE-CHECK for {venue} under `code/`.\n"
            f"{env_boundary}Available files (first 40): {files_preview}\n{skipped_clause}"
            f"Prior open critical/major findings to verify:\n{prior_lines}\n{diff_block}{paper_clause}"
            "Rules: mark each prior ID as `resolved` or `still_open`; raise NEW critical/major issues ONLY in changed code; "
            "put any unrelated discoveries in non-blocking `later`.\n"
            'Return STRICT JSON only:\n{"soundness_5": 1-5, "summary": "...", "resolved_ids": [...], "still_open_ids": [...], '
            '"issues": [{"id": "C1", "severity": "critical|major|minor", "fix_type": "code|experiment|paper_mismatch", '
            '"where": "code/file.py:line", "summary": "...", "pattern": "...", "smoke_assertion": "..."}], '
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
        "10. Method-to-code parity (every equation, module, and hyperparameter described in paper.tex must map to exact code lines; "
        "flag missing or differing implementations).\n"
        "11. Scoring symmetry (verify main method and every baseline pass through identical scoring scripts, metric settings, "
        "judge prompts/inputs, and evaluation splits).\n"
        f"{paper_clause}For every issue include `pattern` (how to grep for the whole class) and `smoke_assertion` (1-line check).\n"
        'Return STRICT JSON only:\n{"soundness_5": 1-5, "summary": "...", '
        '"issues": [{"id": "C1", "severity": "critical|major|minor", "fix_type": "code|experiment|paper_mismatch", '
        '"where": "code/file.py:line", "summary": "...", "pattern": "...", "smoke_assertion": "..."}], '
        '"sources_consulted": [...]}\n'
    )


def validate_code_audit_payload(
    parsed: dict | None, *, prior_open: list[dict] | None = None
) -> tuple[bool, list[dict], list[str], list[str], list[str], str]:
    """Validate structured code-audit response schema and persistent prior-blocker set O_{t+1} = (O_t \\ R_t) U N_t."""
    sev_rank = {"fatal": 0, "critical": 0, "major": 1, "minor": 2}
    fix_types = {"code", "experiment", "paper_mismatch"}
    if prior_open is not None and not isinstance(prior_open, list):
        return False, [], [], [], [], "malformed `prior_open`: expected list"

    def _strict_ids(raw: Any, field: str) -> tuple[list[str] | None, str]:
        if raw is None:
            return [], ""
        if not isinstance(raw, list):
            return None, f"malformed `{field}`: expected list of non-blank IDs"
        out: list[str] = []
        for x in raw:
            if not isinstance(x, str) or not (s := x.strip()):
                return None, f"blank or non-string ID in `{field}`"
            if s in out:
                return None, f"duplicate ID {s!r} in `{field}`"
            out.append(s)
        return out, ""

    prior_ids: list[str] = []
    for it in prior_open or []:
        if isinstance(it, dict):
            pid = str(it.get("id") or "").strip()
        elif isinstance(it, str):
            pid = it.strip()
        else:
            pid = ""
        if not pid:
            return False, list(prior_open or []), [], [], [], "ambiguous prior blocker with blank ID"
        if pid in prior_ids:
            return (
                False,
                list(prior_open or []),
                [],
                list(dict.fromkeys(prior_ids)),
                [],
                f"ambiguous duplicate prior blocker ID: {pid!r}",
            )
        prior_ids.append(pid)

    def _fail(msg: str) -> tuple[bool, list[dict], list[str], list[str], list[str], str]:
        return False, list(prior_open or []), [], list(prior_ids), [], msg

    if not isinstance(parsed, dict):
        return _fail("missing or non-JSON code-audit response")
    if "issues" not in parsed or not isinstance(parsed.get("issues"), list):
        return _fail("incomplete code-audit schema: missing required `issues` list")

    s5 = parsed.get("soundness_5")
    try:
        s5_ok = (
            isinstance(s5, (int, float))
            and not isinstance(s5, bool)
            and not (isinstance(s5, int) and abs(s5) > 10**18)
            and (1.0 <= float(s5) <= 5.0)
        )
    except OverflowError:
        s5_ok = False
    if not s5_ok:
        return _fail("incomplete code-audit schema: missing valid numeric `soundness_5` (1-5)")

    issues: list[dict[str, Any]] = []
    seen_iids: set[str] = set()
    for idx, it in enumerate(parsed.get("issues") or [], 1):
        if not isinstance(it, dict) or not isinstance(it.get("summary"), str) or not it["summary"].strip():
            return _fail(f"malformed code-audit issue #{idx}: expected object with non-empty string `summary`")
        text_fields = ("where", "pattern", "smoke_assertion", "severity", "fix_type")
        if any(it.get(k) is not None and not isinstance(it.get(k), str) for k in text_fields):
            return _fail(f"malformed code-audit issue #{idx}: non-string field")
        if "id" in it and (not isinstance(it.get("id"), str) or not it["id"].strip()):
            return _fail(f"malformed code-audit issue #{idx}: blank or non-string finding `id`")
        raw_id = it["id"].strip() if "id" in it else f"C{idx}"
        if raw_id in seen_iids:
            return _fail(f"duplicate code-audit finding `id`: {raw_id!r}")
        seen_iids.add(raw_id)
        sev = it["severity"].strip().lower() if isinstance(it.get("severity"), str) and it["severity"].strip() else "major"
        ft = it["fix_type"].strip().lower() if isinstance(it.get("fix_type"), str) and it["fix_type"].strip() else "code"
        if sev not in sev_rank or ft not in fix_types:
            return _fail(f"malformed code-audit issue #{idx}: invalid severity={sev!r} or fix_type={ft!r}")
        issues.append(
            {
                "id": raw_id,
                "severity": sev,
                "fix_type": ft,
                "where": (it.get("where") or "").strip(),
                "summary": it["summary"].strip(),
                "pattern": (it.get("pattern") or "").strip(),
                "smoke_assertion": (it.get("smoke_assertion") or "").strip(),
            }
        )

    resolved_ids, r_err = _strict_ids(parsed.get("resolved_ids"), "resolved_ids")
    if resolved_ids is None:
        return _fail(r_err)
    still_open_raw, s_err = _strict_ids(parsed.get("still_open_ids"), "still_open_ids")
    if still_open_raw is None:
        return _fail(s_err)
    overlap = set(resolved_ids) & set(still_open_raw)
    if overlap:
        return _fail(f"contradictory blocker ID(s) in both resolved_ids and still_open_ids: {sorted(overlap)}")
    if prior_ids:
        unknown_res = [rid for rid in resolved_ids if rid not in set(prior_ids)]
        if unknown_res:
            return _fail(f"unknown resolved blocker ID(s) absent from prior open set: {unknown_res}")
    elif resolved_ids:
        return _fail(f"resolved_ids provided without prior open blockers: {resolved_ids}")

    still_open = list(still_open_raw)
    accounted = set(resolved_ids) | set(still_open_raw)
    missing_prior = [pid for pid in prior_ids if pid not in accounted]
    still_open.extend(missing_prior)
    return True, issues, resolved_ids, still_open, missing_prior, ""


PITCH_KEYS = frozenset({"open_problem", "why_prior_fail", "one_change", "lab_bookkeeping", "ready_to_draft"})


def validate_pitch_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    """Enforce exact 5-key Stage 0 Cold-Advisor pitch schema and strict value types."""
    def _fail(err: str) -> tuple[bool, dict[str, Any], str]:
        fallback = {
            "open_problem": "",
            "why_prior_fail": "unclear",
            "one_change": "",
            "lab_bookkeeping": [err],
            "ready_to_draft": False,
        }
        return False, fallback, err

    if not isinstance(parsed, dict):
        return _fail("pitch response is not a valid JSON object")
    keys = set(parsed.keys())
    if keys != PITCH_KEYS:
        return _fail(
            f"pitch JSON keys mismatch (missing={sorted(PITCH_KEYS - keys)}, extra={sorted(keys - PITCH_KEYS)})"
        )
    cleaned: dict[str, Any] = {}
    for k in ("open_problem", "why_prior_fail", "one_change"):
        v = parsed.get(k)
        if not isinstance(v, str) or not v.strip():
            return _fail(f"pitch.{k} must be a non-empty string")
        cleaned[k] = v.strip()
    lb = parsed.get("lab_bookkeeping")
    rtd = parsed.get("ready_to_draft")
    if not isinstance(lb, list) or not all(isinstance(x, str) for x in lb):
        return _fail("pitch.lab_bookkeeping must be a list of strings")
    if type(rtd) is not bool:
        return _fail("pitch.ready_to_draft must be a boolean")
    cleaned["lab_bookkeeping"] = [x.strip() for x in lb if x.strip()]
    cleaned["ready_to_draft"] = rtd
    return True, cleaned, ""


CLOSEREAD_DEFECT_CLASSES = frozenset(
    {"symbol_index", "grounding_jargon", "parity_confounder", "layering", "paragraph_unity"}
)


def build_closeread_prompt(
    section_title: str,
    section_text: str,
    manifest: str,
    *,
    venue: str = "ICML",
    focus: str = "",
    section_idx: int = 1,
    total_sections: int = 1,
    env_boundary: str = "",
    audit_summary: str | dict[str, Any] | None = None,
) -> str:
    """Build an isolated single-section close-read prompt with cross-section manifest, audit precedence & no 5-item cap."""
    focus_line = f"Extra focus: {focus}\n" if focus else ""
    det_clause = DETERMINISTIC_PRECEDENCE_CONTRACT + format_audit_summary_block(audit_summary)
    return (
        f"You are performing an adversarial single-section close-read ({section_idx}/{total_sections}: {section_title}) "
        f"for {venue}.\n{env_boundary}{venue_tradition_clause(venue)}{det_clause}"
        "NO 5-item cap: list EVERY concrete defect found in this section; never merge or drop real defects. "
        "Check 5 classes against this section and the Cross-Section Symbol & Exhibit Manifest below:\n"
        "1. `symbol_index` (undefined/overloaded symbols, 0-vs-1 index drift, bound mismatches, unreachable preconditions); "
        "2. `grounding_jargon` (metrics/ablations/shorthand cited before definition, coined compound headings, "
        "non-standard jargon, homemade metaphorical buzzwords or `\\mathcal{U}_0`-style letter classes renaming canonical "
        "ML/dynamical-systems/control/signal concepts, leaked internal run/code/counterexample codenames such as "
        "`Warm-Fixed`/`L8`/`CE 4.1`/`SoftmaxCoreBlock`); "
        "3. `parity_confounder` (claim-exhibit-appendix mismatches vs manifest, orphan caption columns, ghost claims, "
        "hidden confounders); "
        "4. `layering` (premature equations/constants/scheduling in Abstract/Intro/Conclusion; inverted theory order "
        "dropping 3+ part monolithic theorems before phenomenon/minimal object/intuition/proof sketch; rebuttal tone or appendix "
        "specs in Experiments); "
        "5. `paragraph_unity` (multi-topic paragraphs or caveat/patch grafts -> table-first relocation + whole-paragraph rewrite).\n"
        "Repo-wide sibling sweep (MANDATORY): for EVERY defect class found, provide `sibling_sweep` naming the exact "
        "pattern/scope to sweep across ALL other sections, tables, and appendices so sibling defects are fixed in one pass.\n"
        f"{focus_line}"
        'Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n'
        '{"section": "...", "verdict": "PASS|FIX", "summary": "...", "defects": [{"severity": "fatal|major|minor", '
        '"defect_class": "symbol_index|grounding_jargon|parity_confounder|layering|paragraph_unity", '
        '"location": "...", "search_quote": "exact verbatim quote", "issue": "...", "fix": "...", '
        '"sibling_sweep": "repo-wide pattern/scope to check sibling occurrences"}]}\n\n'
        f"--- CROSS-SECTION SYMBOL & EXHIBIT MANIFEST ---\n{manifest}\n"
        f"--- SECTION {section_idx}/{total_sections}: {section_title} ---\n{section_text}\n--- END ---"
    )
