"""Prompt builders, Gate 1-3 card renderers, and blocker triage for review_panel.py."""

from __future__ import annotations

import re
import sys

sys.dont_write_bytecode = True

PERSONAS: dict[str, tuple[str, str]] = {
    "calibrated": (
        "Calibrated Conference Reviewer (1-6 Scale)",
        "Calibrated {venue} senior reviewer on the 1-6 scale (6=Strong Accept .. 1=Strong Reject). Strip packaging first, anchor on exact table/control numbers, enforce symmetric Claim == Evidence (overclaims and underselling), and list at most 3 concrete macro blockers.",
    ),
    "fair": (
        "Evidence-Driven Reviewer (1-6 Scale)",
        "Strict, fair {venue} reviewer on the 1-6 scale judging solely from verified evidence: matched baselines (supervision, compute/wall-clock, trivial controls), seed counts/CIs, theorem assumptions, and Claim == Evidence.",
    ),
    "hostile": (
        "Adversarial Stress-Test Reviewer (1-6 Scale)",
        "Skeptical, adversarial {venue} reviewer on the 1-6 scale hunting for fatal flaws: shortcuts, missing strong baselines, unstated assumptions, numerical contradictions, and failure regimes, with minimal falsifiable fixes.",
    ),
    "friendly": (
        "Constructive Champion Reviewer (1-6 Scale)",
        "Constructive senior {venue} reviewer on the 1-6 scale identifying what stands out, checking whether Abstract/Intro foreground the strongest verified result, and naming the smallest fixes for +1.",
    ),
}


def extract_pitch_excerpt(manuscript: str, *, max_chars: int = 12000) -> str:
    """Keep only Title, Abstract, Introduction, and Figure 1 so Gate 1 pitch cold-reads Page 1 only."""
    text = (manuscript or "").strip()
    if len(text) <= 4000 or ("\\section" not in text and "\\begin{abstract}" not in text):
        return text[:max_chars]

    parts: list[str] = []
    if m_title := re.search(r"\\title(?:\[[^\]]*\])?\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", text, re.S):
        parts.append(m_title.group(0).strip())
    if m_abs := re.search(r"\\begin\{abstract\}.*?\\end\{abstract\}", text, re.S):
        parts.append(m_abs.group(0).strip())

    # Capture Introduction section up to the next top-level \section
    m_intro = re.search(
        r"\\section\*?\{[^}]*(?:Introduction|引言|导言)[^}]*\}.*?(?=\\section\*?\{|\Z)",
        text,
        re.S | re.I,
    )
    if m_intro:
        parts.append(m_intro.group(0).strip()[:5000])

    # Capture Figure 1 block if not already included in Introduction
    m_fig = re.search(r"\\begin\{figure\*?\}.*?\\end\{figure\*?\}", text, re.S)
    if m_fig and m_fig.group(0).strip() not in "\n".join(parts):
        parts.append(m_fig.group(0).strip()[:2000])

    excerpt = "\n\n".join(parts).strip()
    return (excerpt or text)[:max_chars]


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


def build_pitch_prompt(excerpt: str, *, venue: str, sha: str, focus: str = "", image_path: str = "") -> str:
    extra = f"\nAuthor focus question: {focus}\n" if focus else ""
    fig_line = f"\nFigure 1 visual for inspection: `{image_path}` (verify whether Figure 1 visually matches your `plain_essence`).\n" if image_path else ""
    return (
        f"Role: Cold-Read {venue} Area Chair doing a 2-minute Gate 1 Pitch Check (Title + Abstract + Intro + Fig. 1 only; never edit files).{extra}{fig_line}\n"
        "Evaluate strictly from the Page-1 pitch:\n"
        "  1. `plain_essence`: 1-2 jargon-free sentences stating what YOU think the single main finding is (used to cross-check against the author's intent).\n"
        "  2. `core_bet`: What concrete belief, metric, or capability this pitch challenges or unlocks (flag if it attacks a strawman).\n"
        "  3. `exhibit_gaps`: At most 2 missing controls, baselines, or exhibits that must exist in experiments BEFORE drafting full prose.\n"
        "  4. `packaging_risk`: `none` | `forced_method_wrapper` (an empirical finding disguised as a method) | `overclaimed` | `unclear_stakes`.\n"
        "  5. `ready_to_draft`: boolean (`true` iff the 3-step story lands clearly and needs no major pivot before writing the body).\n\n"
        "Output ONLY one valid JSON object matching this schema:\n"
        f'{{\n  "mode": "pitch", "venue": "{venue}", "manuscript_sha": "{sha}",\n'
        '  "plain_essence": "1-2 plain sentences of the main finding as read cold.",\n'
        '  "core_bet": "Belief/metric/capability challenged or unlocked.",\n'
        '  "exhibit_gaps": ["Missing control/exhibit needed before drafting, or empty list"],\n'
        '  "packaging_risk": "none|forced_method_wrapper|overclaimed|unclear_stakes",\n'
        '  "ready_to_draft": true,\n'
        '  "top_fix_before_drafting": "Single highest-leverage pitch/experiment adjustment, or None needed."\n'
        f"}}\n\nPITCH EXCERPT START:\n{excerpt}\nPITCH EXCERPT END\n"
    )


def build_compare_prompt(draft_a: str, draft_b: str, *, venue: str, focus: str = "") -> str:
    extra = f"\nFocus check: {focus}\n" if focus else ""
    return (
        f"Role: Blind Pairwise {venue} Senior Reviewer (Gate 3). Two revisions of the same paper follow in RANDOM order: DRAFT A and DRAFT B.{extra}\n"
        "Judge strictly from the texts on the page (never edit files):\n"
        "  1. **Soundness first**: Did either draft claim more than its evidence supports, or drop a control, baseline, or essential scope statement? "
        "A smoother draft that overclaims is WORSE (`soundness_regression` names the overclaiming draft, or `none`).\n"
        "  2. **Story & clarity**: Which draft makes the central question, main finding, and key numbers clearer without defensive clutter?\n"
        "  3. Ignore trivial formatting differences; output `tie` if both revisions are effectively equal.\n\n"
        "Output ONLY one valid JSON object matching this schema:\n"
        "{\n"
        '  "mode": "compare",\n'
        '  "preferred": "A|B|tie",\n'
        '  "soundness_regression": "A|B|none",\n'
        '  "confidence_5": 4,\n'
        '  "essence_a": "1-2 plain sentences of Draft A main finding.",\n'
        '  "essence_b": "1-2 plain sentences of Draft B main finding.",\n'
        '  "reasons": ["Up to 3 concrete differences justifying the preference"],\n'
        '  "human_decision_note": "One-sentence recommendation for the human author."\n'
        "}\n\n"
        f"=== DRAFT A START ===\n{draft_a}\n=== DRAFT A END ===\n\n"
        f"=== DRAFT B START ===\n{draft_b}\n=== DRAFT B END ===\n"
    )


def build_triage(reviews: list[dict], cross_review: dict | None = None) -> dict:
    """Split blockers into [EVIDENCE] (return to experiment loop) vs [STORY/PROSE] (polish only)."""
    ok_reviews = [r for r in reviews if r.get("ok")] + ([cross_review] if (cross_review and cross_review.get("ok")) else [])
    seen: set[tuple[str, str, str]] = set()
    evidence: list[dict] = []
    story_prose: list[dict] = []
    for r in ok_reviews:
        for b in r.get("blockers") or []:
            key = (str(b.get("kind")), str(b.get("location")), str(b.get("issue")).strip().lower())
            if key in seen:
                continue
            seen.add(key)
            if b.get("kind") in ("factual_defect", "missing_evidence"):
                evidence.append(b)
            else:
                story_prose.append(b)
    if not ok_reviews:
        return {
            "evidence_blockers": [],
            "story_prose_blockers": [],
            "recommended_gate": "review_error",
        }
    has_major_ev = any(b.get("severity") in ("fatal", "major") for b in evidence)
    misaligned = any(r.get("claim_alignment") != "matched" for r in ok_reviews)
    if has_major_ev:
        gate = "return_to_experiment_loop"
    elif evidence or story_prose or misaligned:
        gate = "polish_only"
    else:
        gate = "ready_to_freeze"
    return {
        "evidence_blockers": evidence,
        "story_prose_blockers": story_prose,
        "recommended_gate": gate,
    }


def render_summary_md(summary: dict) -> str:
    stop = summary["stop_signal"]
    triage = summary.get("triage") or build_triage(summary.get("reviews") or [])
    lines = [
        f"# Review Panel ({summary['venue']})", "",
        f"- Target: `{summary['target']}` (`sha256:{summary['manuscript_sha']}`, {len(summary['files'])} files)",
        f"- Model: `{summary['model']}` · Round: `{stop['round_number']}` · Generated: `{summary['created_at']}`",
        f"- Status: `ready_to_freeze={str(stop['ready_to_freeze']).lower()}` (`{stop['action']}`) — {stop['reason']}",
        *([f"- Round Note: {stop['round_advisory']}"] if stop.get("round_advisory") else []),
        "", "## Gate 2 Human Triage (`[EVIDENCE]` vs. `[STORY/PROSE]`)", "",
        f"- Recommended Next Gate: **`{triage['recommended_gate']}`** *(Human decides; never paper over `[EVIDENCE]` gaps with prose caveats.)*",
        f"- **Bucket A `[EVIDENCE / CODE / MATH]` (`{len(triage['evidence_blockers'])}`)**:",
        *(
            [f"  - **[{b['severity'].upper()} · {b['kind']}]** (`{b['location']}`) {b['issue']}" for b in triage["evidence_blockers"]]
            or ["  - None."]
        ),
        f"- **Bucket B `[STORY / PROSE / VISUAL]` (`{len(triage['story_prose_blockers'])}`)**:",
        *(
            [f"  - **[{b['severity'].upper()} · {b['kind']}]** (`{b['location']}`) {b['issue']}" for b in triage["story_prose_blockers"]]
            or ["  - None."]
        ),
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


def render_pitch_md(result: dict) -> str:
    p = result.get("pitch") or {}
    lines = [
        f"# Gate 1 Pitch Cold-Read ({result['venue']})", "",
        f"- Target: `{result['target']}` (`sha256:{result['manuscript_sha']}`) · Model: `{result['model']}`",
        *([f"- Figure 1 Image: `{result['image']}`"] if result.get("image") else []),
        f"- Ready to Draft Full Body: **`{p.get('ready_to_draft')}`** · Packaging Risk: `{p.get('packaging_risk', 'unknown')}`",
        "", "## Cold-Reader Mirror (Compare Against Lead's 5-Sentence Plain-Language Summary)", "",
        f"- **Reviewer `plain_essence`**: {p.get('plain_essence') or '(missing)'}",
        f"- **Core Bet Understood**: {p.get('core_bet') or '(missing)'}",
        f"- **Top Fix Before Drafting**: {p.get('top_fix_before_drafting') or 'None needed.'}",
        "", "## Lead 5-Sentence Plain-Language Check (Deliver to Researcher in Chat)", "",
        "- 1. **Research question**: What was previously assumed or missing, and why does it matter?",
        "- 2. **Core finding / mechanism**: One plain sentence + one concrete example (no jargon/formulas).",
        "- 3. **Strongest evidence**: 1-2 memorable round numbers vs. baseline.",
        "- 4. **3-step story chain**: Phenomenon -> mechanism -> fix/boundary (one line per step).",
        "- 5. **Weakest link**: Which step has the thinnest evidence and how to close it.",
        "", "## Exhibit Gaps (Return to Experiment Loop Before Prose If Non-Empty)", "",
        *([f"- {g}" for g in (p.get("exhibit_gaps") or [])] or ["- None."]),
    ]
    return "\n".join(lines) + "\n"


def render_compare_md(result: dict) -> str:
    v = result["votes"]
    lines = [
        f"# Gate 3 Pairwise Blind Decision Card ({result['venue']})", "",
        f"- Candidate (new): `{result['new_target']}` (`sha256:{result['new_sha']}`)",
        f"- Baseline (old): `{result['old_target']}` (`sha256:{result['old_sha']}`)",
        f"- Votes (`n={v['total']}`): **new={v['new_wins']}**, **old={v['old_wins']}**, **tie={v['ties']}** · Soundness regressions flagged on new: **`{v['new_soundness_regressions']}`**",
        f"- Recommended Action (Human decides; no automatic git reset): **`{result['recommended_action']}`**",
        "", "## Judge Breakdown", "",
    ]
    for j in result.get("judges") or []:
        if not j.get("ok"):
            lines.append(f"- Judge #{j['index']} (order `{j['order']}`): ERROR — {j.get('error')}")
            continue
        lines.extend([
            f"- **Judge #{j['index']}** (blind order `{j['order']}`, conf `{j.get('confidence_5')}/5`): preferred **`{j['preferred_mapped']}`** · soundness regression: **`{j['soundness_regression_mapped']}`**",
            f"  - New `plain_essence`: {j.get('essence_new', '')}",
            f"  - Old `plain_essence`: {j.get('essence_old', '')}",
            *(f"  - Reason: {r}" for r in (j.get("reasons") or [])),
            *([f"  - Note: {j['human_decision_note']}"] if j.get("human_decision_note") else []),
        ])
    return "\n".join(lines) + "\n"
