"""Run a blind de-packaged 6-point venue review (1 LLM call by default) or multi-persona AC stress test.

Default mode (`--personas calibrated`, **1 LLM call total**) follows the validated de-packaged 6-point protocol:
  1. Plain-language essence (2–3 jargon-free sentences: what concrete problem it solves and how);
  2. De-packaging audit (true load-bearing contributions vs. secondary packaging / competing storylines);
  3. Official 1–6 venue score (`6=Strong Accept, 5=Accept, 4=Weak Accept, 3=Weak Reject, 2=Reject, 1=Strong Reject`)
     anchored on exact controls/numbers, enforcing symmetric `Claim == Evidence` (`VETO_UNDERSHRINK` + `RESTORE_STRENGTH`);
  4. At most 3 macro ceiling blockers (zero 15-item AI nitpick checklists);
  5. Single highest-leverage focus edit + single `+1` score experiment lever, hard-stopping on `CONVERGED_STOP_REVISING`.

Accepts compiled `.pdf` manuscripts (via PyMuPDF), `.tex` files/directories, or `.md` drafts:

    python skills/paper-write/scripts/review_panel.py <paper.pdf|paper_dir> --out-dir <out> [--venue ICML] [--cross-family]
    python skills/paper-write/scripts/review_panel.py <paper_dir> --out-dir <out> --personas fair,hostile [--triage-only]
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True

ROOT_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(ROOT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(ROOT_SCRIPTS))
import rds_profile  # noqa: E402

PERSONAS: dict[str, dict[str, str]] = {
    "calibrated": {
        "label": "Calibrated De-Packaging Conference Reviewer (Single-Pass 1–6 Scale)",
        "stance": (
            "You are a calibrated, technically sharp {venue} senior reviewer scoring on the official 6-point conference "
            "scale (cf. ICML 2026 Reviewer Instructions: 6=Strong Accept, 5=Accept, 4=Weak Accept, 3=Weak Reject, "
            "2=Reject, 1=Strong Reject). Before judging, strip away academic packaging: explain in plain everyday "
            "language what concrete problem the paper solves and how, separate the 1–2 true load-bearing contributions "
            "(mechanisms, intermediate controls, or evaluation lenses that carry the conclusions) from secondary "
            "packaging/clutter, justify your 1–6 vote with exact table/control numbers, cap ceiling blockers at <=3 "
            "macro issues (never a 15-item nitpick checklist), and enforce symmetric `Claim == Evidence` (flagging "
            "both factual overclaims AND AI-induced self-belittling/underselling)."
        ),
    },
    "friendly": {
        "label": "Friendly Champion Reviewer",
        "stance": (
            "You are a constructive, receptive senior reviewer who wants to champion a solid paper "
            "at {venue}. Identify what genuinely stands out, check whether the key narrative and Fig. 1 "
            "make the contribution unmistakable, and list the smallest targeted clarifications or "
            "ablations that would move this paper from Weak Accept to Strong Accept."
        ),
    },
    "fair": {
        "label": "Calibrated Area-Chair / Borderline Reviewer",
        "stance": (
            "You are a strict, calibrated {venue} reviewer who scores solely on verified evidence. "
            "Check baseline fairness (matched supervision, equal compute/wall-clock, zero-action/trivial controls), "
            "seed counts and CIs, theorem-to-code premise alignment, and whether claims match the tables without overstatement. "
            "Symmetrically flag over-defense and narrative dilution: warn if the Abstract ending or Conclusion opening "
            "advertises a rival baseline or caveat instead of the core contribution, if Intro/Method piles up 'zero X / no Y' "
            "non-feature lists, or if theorem prose is needlessly dense or opaque."
        ),
    },
    "hostile": {
        "label": "Adversarial Hostile Reviewer (Reject-Seeking)",
        "stance": (
            "You are a skeptical, adversarial {venue} reviewer actively looking for fatal flaws that justify "
            "Reject / Strong Reject. Hunt relentlessly for data/eval shortcuts, unfair or missing strong baselines, "
            "unstated theorem assumptions, weak novelty / incremental engineering dressed as theory, worst-case "
            "failure slices, and audit-scar or overclaiming prose. For every fatal objection, specify the exact "
            "cheapest <=2h experiment or text cut that would neutralize it."
        ),
    },
}

DEFAULT_PERSONAS = ("calibrated",)
SCORE6_TO_10: dict[int, float] = {6: 8.6, 5: 7.4, 4: 6.2, 3: 4.8, 2: 3.5, 1: 2.0}
MAX_BUNDLE_CHARS = 90000
MAX_APPROVED_ACTIONS = 5
AC_BUCKETS = (
    "RESTORE_STRENGTH",
    "REAL_DEFECT",
    "CLARITY_SHIELD",
    "HUMAN_TOXIC_NITPICK",
    "ALREADY_SATISFIED_OR_FALSE",
)

VENUE_CALIBRATION_GUIDE: dict[str, str] = {
    "frontier_ml": (
        "Top-tier ML/CV/NLP conference (ICML / NeurIPS / ICLR / CVPR / ACL, ~22-26% accept): "
        "8.0-9.0 = Strong Accept (clean mechanism, matched 3-seed baselines, zero math/table flaws, crisp prose); "
        "6.5-7.5 = Accept (sound contribution + verified main-task gain + honest §5/§7 boundary, even if secondary sub-ingredients share credit); "
        "5.5-6.0 = Borderline (1 fixable attribution/scope gap, no broken math); <=4.5 = Reject (false table claims, math bug, or missing primary control)."
    ),
    "broad_conf": (
        "Focused IEEE/ACM/AAAI conference (ICME / ICIP / WACV / BMVC / MM / AAAI / IJCAI, ~25-32% accept): "
        "7.5-8.5 = Strong Accept (clear problem + verified multi-dataset or real-hardware gain + clean presentation; "
        "complete-operator gains are sufficient without exhausting every combinatoric sub-ablation); "
        "6.5-7.4 = Clear Accept (solid empirical + efficiency trade-off, honest scope); "
        "5.5-6.0 = Borderline; <=4.5 = Reject (factual contradiction or broken evaluation)."
    ),
}

_BROAD_CONF_VENUES = frozenset({"icme", "icip", "wacv", "bmvc", "mm", "acmmm", "aaai", "ijcai", "icassp", "interspeech", "iros", "icra"})
_TOXIC_HUMAN_PROSE_RE = re.compile(
    r"\b(?:wherever\s+it\s+appears|every\s+mention|throughout\s+the\s+(?:paper|manuscript)|"
    r"in\s+the\s+abstract[^.\n]{0,60}\b(?:exploratory|preliminary|spans?\s+zero|crosses\s+zero|conditional\s+on\s+seeds?)|"
    r"call\s+(?:the\s+)?(?:\w+\s+)?exploratory\s+at\s+first\s+mention|"
    r"report\s+both\s+[^.\n]{0,40}\s+together\s+in\s+the\s+abstract)\b|"
    r"每次提及都注明|到处注明|在摘要中标明探索性",
    re.I,
)
# One-vote veto against reviewer prescriptions that shrink verified mechanism/complete-operator value below Evidence.
_UNDERSHRINK_VETO_RE = re.compile(
    r"\b(?:as\s+(?:the\s+|an?\s+)?implementation\s+(?:lemma|detail|note|trick)\b|"
    r"downgrade\s+[^.\n]{0,50}\bto\s+(?:an?\s+)?(?:implementation|heuristic|empirical\s+observation)|"
    r"(?:describe|identify|label|frame|call)\s+[^.\n]{0,60}\bas\s+(?:exploratory|preliminary|tentative|anecdotal)\b|"
    r"state\s+that\s+the\s+separate\s+contribution\s+of\s+[^.\n]{0,50}\bis\s+unknown|"
    r"(?:scope|restrict|limit)\s+[^.\n]{0,50}\bto\s+the\s+tested\s+(?:weights|checkpoints|schedules)\s+in\s+the\s+abstract)\b|"
    r"降格为(?:实现引理|工程技巧|经验观察)|标为探索性",
    re.I,
)
# Detect stock underselling already present in the manuscript's high-salience Abstract / Intro pitch.
_STOCK_UNDERSOLD_PITCH_RE = re.compile(
    r"\b(?:exploratory\s+(?:ranking|study|comparison|evaluation|result)|"
    r"(?:in|on|for)\s+the\s+tested\s+checkpoints\b|"
    r"implementation\s+(?:lemma|note|trick)\b|"
    r"we\s+(?:merely\s+)?attempt\s+to\b|"
    r"provides?\s+a\s+(?:modest|preliminary|tentative)\s+(?:gain|improvement))\b|"
    r"探索性(?:排序|对比|观察)|仅在所测权重下|实现引理",
    re.I,
)
_TABLE_OR_THM_BLOCK_RE = re.compile(
    r"\\begin\{(?:table\*?|tabular\*?|threeparttable|proposition|theorem|lemma)\}[\s\S]{0,6000}?\\end\{(?:table\*?|tabular\*?|threeparttable|proposition|theorem|lemma)\}",
    re.I,
)
_WORD_TOKEN_RE = re.compile(r"[a-z0-9]{3,}|[\u4e00-\u9fff]{2,}", re.I)


def _extract_evidence_vs_claim_digest(manuscript: str, *, max_table_chars: int = 16000) -> str:
    """Extract Title/Abstract/Intro pitch alongside ALL tables & theorems so Evidence>Claim is never truncated."""
    pitch_head = manuscript[:7000].strip()
    blocks: list[str] = []
    used = 0
    for m in _TABLE_OR_THM_BLOCK_RE.finditer(manuscript):
        blk = m.group(0).strip()
        if used + len(blk) > max_table_chars:
            break
        blocks.append(blk)
        used += len(blk)
    if not blocks:
        md_tables = [
            ln for ln in manuscript.splitlines()
            if ln.strip().startswith("|") and ln.strip().endswith("|")
        ]
        if md_tables:
            blocks.append("\n".join(md_tables[:80]))
    tables_txt = "\n\n".join(blocks) if blocks else "(see inline tables/numbers in manuscript excerpt below)"
    return (
        "[CLAIMED PITCH (Title / Abstract / Opening Sections)]:\n"
        f"{pitch_head}\n\n"
        "[VERIFIED EVIDENCE CEILING (All Tables & Propositions/Theorems Extracted Full-Paper)]:\n"
        f"{tables_txt}\n"
    )


def _scan_stock_underselling(manuscript: str) -> list[dict]:
    """0-token scan of high-salience opening text (Abstract/Intro) for AI-induced self-deprecation (`Claim < Evidence`)."""
    head = manuscript[:8000]
    found: list[dict] = []
    seen_phrases: set[str] = set()
    for m in _STOCK_UNDERSOLD_PITCH_RE.finditer(head):
        hit = " ".join(m.group(0).split())
        key = hit.lower()
        if key in seen_phrases:
            continue
        seen_phrases.add(key)
        found.append({
            "id": f"US-{len(found)+1}",
            "merged_ids": [f"US-{len(found)+1}"],
            "bucket": "RESTORE_STRENGTH",
            "severity": "major",
            "persona": "ac_calibrator",
            "location": "Abstract / Introduction",
            "canonical_home": "Title / Abstract / Introduction Contributions",
            "issue": f"Undersold claim (`Evidence > Claim`): high-salience pitch uses self-belittling phrasing '{hit}'.",
            "surgical_action_or_reason": (
                f"Replace '{hit}' with direct affirmative framing matched to the full verified table/theorem ceiling; "
                "move any protocol detail once to Experimental Setup."
            ),
            "rerouted_from_high_salience": False,
            "net_word_delta_cap": 0,
        })
    return found


def _venue_tier_guide(venue: str) -> tuple[str, str]:
    v = (venue or "").strip().lower()
    for token in _BROAD_CONF_VENUES:
        if token in v:
            return "broad_conf", VENUE_CALIBRATION_GUIDE["broad_conf"]
    return "frontier_ml", VENUE_CALIBRATION_GUIDE["frontier_ml"]


def _resolve_calibrator_model(raw_model: str) -> str:
    cand = (raw_model or "review-calibrator").strip()
    resolved = rds_profile.role_model(cand)
    if cand == "review-calibrator" and resolved == "review-calibrator":
        return rds_profile.role_model("editorial-reviewer")
    return resolved


def _resolve_cross_family_model(raw_model: str) -> str:
    cand = (raw_model or "cross-family-reviewer").strip() or "cross-family-reviewer"
    resolved = rds_profile.role_model(cand, skill="paper-write")
    if resolved == "cross-family-reviewer":
        return os.environ.get("RDS_CROSS_FAMILY_MODEL", "step-5").strip() or "step-5"
    return resolved


def _check_cross_family_lineage(primary_model: str, cross_model: str) -> tuple[str, str, bool, str | None]:
    l1 = rds_profile.model_lineage(primary_model, skill="paper-write")
    l2 = rds_profile.model_lineage(cross_model, skill="paper-write")
    independent = bool(l1 and l2 and l1 != l2)
    warning: str | None = None
    if l1 and l2 and l1 == l2:
        warning = (
            f"WARNING: primary ({primary_model}) and cross-family ({cross_model}) share identical vendor lineage "
            f"'{l1}'; pass a distinct model family via --cross-model for independent calibration."
        )
    elif not independent:
        warning = (
            f"WARNING: cross-family lineage independence unverified "
            f"(primary={primary_model}:{l1 or 'unknown'}, cross_family={cross_model}:{l2 or 'unknown'})."
        )
    return l1, l2, independent, warning


def _discover_story_spine(target: Path, repo: Path) -> str:
    roots = [target if target.is_dir() else target.parent, repo]
    for r in roots:
        for cand in (r / "NOTEBOOK.md", r.parent / "NOTEBOOK.md"):
            if cand.is_file():
                try:
                    txt = cand.read_text(encoding="utf-8-sig", errors="replace").strip()
                    if txt:
                        return txt[:2000]
                except OSError:
                    continue
    return ""


_TEX_INPUT_RE = re.compile(r"(?<!\\)%[^\n]*|\\input\{([^}]+)\}")


def _expand_tex_inputs(text: str, *, base_dirs: list[Path], seen: set[Path], depth: int = 0) -> str:
    if depth >= 3:
        return text

    def _repl(m: re.Match) -> str:
        rel = m.group(1)
        if not rel:
            return m.group(0)
        rel_clean = rel.strip()
        if not rel_clean:
            return m.group(0)
        cand_names = [rel_clean] if rel_clean.endswith(".tex") else [f"{rel_clean}.tex", rel_clean]
        for base in base_dirs:
            for name in cand_names:
                cand = (base / name).resolve()
                if cand.is_file() and cand not in seen:
                    inc = cand.read_text(encoding="utf-8-sig", errors="replace")
                    expanded = _expand_tex_inputs(
                        inc,
                        base_dirs=[cand.parent, *base_dirs],
                        seen=seen | {cand},
                        depth=depth + 1,
                    )
                    return f"\n% --- BEGIN \\input{{{rel_clean}}} ---\n{expanded.rstrip()}\n% --- END \\input{{{rel_clean}}} ---\n"
        return m.group(0)

    return _TEX_INPUT_RE.sub(_repl, text)


def _extract_pdf_text(pdf_path: Path) -> str:
    """Extract plain text per page from a compiled manuscript PDF via PyMuPDF (`fitz`)."""
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:
        raise RuntimeError("reading .pdf manuscripts requires PyMuPDF (`pip install pymupdf`)") from exc
    pages: list[str] = []
    with fitz.open(pdf_path) as doc:
        total_pages = len(doc)
        has_any_text = False
        for idx, page in enumerate(doc, 1):
            body = page.get_text("text").strip()
            if body:
                has_any_text = True
                pages.append(f"\n--- [PDF Page {idx}/{total_pages}] ---\n{body}\n")
            else:
                pages.append(f"\n--- [PDF Page {idx}/{total_pages}: image-only / 0 extractable text chars] ---\n")
    text = "".join(pages).strip()
    if not has_any_text or not text:
        raise ValueError(f"extracted PDF text is empty for {pdf_path}")
    return text


def collect_manuscript(target: Path, *, max_chars: int = MAX_BUNDLE_CHARS) -> tuple[str, list[str], str]:
    """Assemble manuscript text from a .pdf/.tex/.md file or LaTeX paper directory, returning (text, files, sha256)."""
    target = target.resolve()
    files: list[Path] = []
    if target.is_file():
        files = [target]
    elif target.is_dir():
        sec_dir = None
        for cand_dir in (
            target / "sections_en",
            target / "latex" / "sections_en",
            target / "sections_zh",
            target / "latex" / "sections_zh",
        ):
            if cand_dir.is_dir() and (any(cand_dir.glob("*.tex")) or any(cand_dir.glob("*.md"))):
                sec_dir = cand_dir
                break
        if sec_dir is not None:
            files = sorted(sec_dir.glob("*.tex")) or sorted(sec_dir.glob("*.md"))
        else:
            all_tex = sorted(target.glob("*.tex"))
            files = [p for p in all_tex if not p.name.endswith("_zh.tex")] or all_tex
            if not files:
                files = sorted(target.glob("*.md"))
            if not files:
                all_pdf = sorted(target.glob("*.pdf"))
                files = [p for p in all_pdf if not p.name.lower().endswith("_zh.pdf")] or all_pdf
    if not files:
        raise ValueError(f"no manuscript .pdf/.tex/.md files found under {target}")

    base_dirs = [target.parent] if target.is_file() else [d for d in (target / "latex", target) if d.is_dir()]
    chunks: list[str] = []
    rel_names: list[str] = []
    h = hashlib.sha256()
    total = 0
    for f in files:
        suffix = f.suffix.lower()
        raw_bytes = f.read_bytes()
        h.update(f.name.encode("utf-8"))
        h.update(raw_bytes)
        if suffix == ".pdf":
            raw = _extract_pdf_text(f)
        else:
            raw = raw_bytes.decode("utf-8-sig", errors="replace")
            if suffix == ".tex":
                raw = _expand_tex_inputs(raw, base_dirs=[f.parent, *base_dirs], seen={f.resolve()})
                h.update(raw.encode("utf-8"))
        rel = f.name if target.is_file() else f.relative_to(target).as_posix()
        rel_names.append(rel)
        header = f"\n===== FILE: {rel} =====\n"
        if total < max_chars:
            if total + len(header) + len(raw) > max_chars:
                keep = max(0, max_chars - total - len(header))
                if keep > 0:
                    chunks.append(header + raw[:keep] + "\n...[truncated]...")
                total = max_chars
            else:
                chunks.append(header + raw)
                total += len(header) + len(raw)
    return "".join(chunks).strip(), rel_names, h.hexdigest()[:16]


def build_prompt(
    persona: str, manuscript: str, *, venue: str, sha: str, focus: str = "", story_spine: str = ""
) -> str:
    spec = PERSONAS[persona]
    stance = spec["stance"].format(venue=venue)
    extra = f"\nAdditional author focus question (still inspect the full paper independently): {focus}\n" if focus else ""
    if persona == "calibrated":
        _, venue_guide = _venue_tier_guide(venue)
        spine_block = f"\nLOCKED AUTHOR STORY SPINE:\n{story_spine}\n" if story_spine else ""
        ev_digest = _extract_evidence_vs_claim_digest(manuscript, max_table_chars=12000)
        return (
            f"Role: {spec['label']} (read-only blind review; never edit files).\n"
            f"{stance}\n"
            f"Venue Calibration Guide: {venue_guide}\n"
            f"{spine_block}{extra}\n"
            "Follow this exact 5-step reasoning order before filling JSON:\n"
            "  1. Plain-Language Essence (`plain_essence`): In 2–3 plain, everyday sentences without buzzwords, explain "
            "what concrete real-world/scientific bottleneck the paper tackles, how its mechanism works intuitively, "
            "and what measurable problem each piece solves.\n"
            "  2. Strip Packaging (`de_packaged_audit`): Separate `true_core_contributions` (the 1–2 load-bearing "
            "controls, mechanisms, or evaluation protocols that genuinely carry the paper — e.g., an intermediate "
            "ablation that isolates why it works, or an evaluation lens that overturns naive rankings) from "
            "`packaging_or_distractions` (inflated naming, secondary wrappers, competing dual storylines, or piled "
            "disclaimers burying the best finding).\n"
            "  3. Official 6-Point Vote (`score_6` in 1..6: 6=Strong Accept, 5=Accept, 4=Weak Accept, 3=Weak Reject, "
            "2=Reject, 1=Strong Reject): Anchor `why_this_score` on specific controls, baselines, and table numbers. "
            "Enforce symmetric `Claim == Evidence`: flag `overclaimed` if prose contradicts tables, and apply a "
            "one-vote veto (`undersold` + `undersold_claims`) if the Abstract/Intro self-deprecates ('exploratory', "
            "'implementation lemma', 'in tested checkpoints') or buries verified multi-metric table wins.\n"
            "  4. Macro Ceiling Blockers (`ceiling_blockers`, AT MOST 3 items — zero 15-item nitpick lists!): Only the "
            "1–3 macro reasons keeping the paper from `+1` point (e.g., unseen-domain generalization boundary, "
            "competing dual storylines, prediction-to-decision gap, or a factual prose-vs-table typo). Mark each as "
            "`REAL_DEFECT` (factual/math/table bug or <=30min zero-retraining check) or `CLARITY_SHIELD` (single-home "
            "Method/Setup/Experiments clarification with net_word_delta <= 0; NEVER ask to paste caveats 'wherever it "
            "appears' or into Abstract closing / Conclusion opening).\n"
            "  5. Highest-Value Subtraction & +1 Lever: Give `top_focus_edit` (the single best subtraction/focus edit "
            "in Abstract/Intro so the strongest finding stands out immediately) and `one_lever_for_plus_one` (the "
            "single most valuable experiment to reach `+1` score, or 'None needed — lock and submit').\n\n"
            "Output ONLY a valid JSON object matching this exact schema (no prose outside JSON):\n"
            "{\n"
            f'  "persona": "calibrated",\n'
            f'  "venue": "{venue}",\n'
            f'  "manuscript_sha": "{sha}",\n'
            '  "score_6": 5,\n'
            '  "decision": "Strong Accept|Accept|Weak Accept|Weak Reject|Reject|Strong Reject",\n'
            '  "confidence_5": 4,\n'
            '  "plain_essence": "2-3 plain jargon-free sentences explaining what problem it solves and how.",\n'
            '  "one_line_summary": "1-sentence takeaway behind your vote.",\n'
            '  "why_this_score": "Specific control/table numbers earning this score and what keeps it from +1.",\n'
            '  "de_packaged_audit": {\n'
            '    "true_core_contributions": ["1-2 genuinely load-bearing contributions"],\n'
            '    "packaging_or_distractions": ["secondary wrappers, buzzwords, or competing storylines diluting focus"]\n'
            "  },\n"
            '  "value_alignment": "matched|undersold|overclaimed",\n'
            '  "human_prose_health": "crisp|cluttered|scarred",\n'
            '  "undersold_claims": [{"id": "US-1", "issue": "...", "canonical_home": "Abstract / Intro", "surgical_action_or_reason": "..."}],\n'
            '  "descar_directives": ["repeated disclaimers to delete if prose is cluttered/scarred"],\n'
            '  "top_focus_edit": "Single highest-leverage focus/subtraction edit in Abstract or Introduction.",\n'
            '  "one_lever_for_plus_one": "Single highest-value experiment for +1 point, or None needed.",\n'
            '  "ceiling_blockers": [\n'
            '    {"bucket": "REAL_DEFECT|CLARITY_SHIELD", "severity": "fatal|major|minor", "issue": "...", '
            '"location": "section/table/eq", "defense_or_exp": "concrete single-home fix or check"}\n'
            "  ]\n"
            "}\n\n"
            f"{ev_digest}\n"
            "MANUSCRIPT START:\n"
            f"{manuscript}\n"
            "MANUSCRIPT END\n"
        )
    return (
        f"Role: {spec['label']} (read-only blind review; never edit files).\n"
        f"{stance}\n"
        f"{extra}\n"
        "Output ONLY a valid JSON object matching this exact schema (no prose outside JSON):\n"
        "{\n"
        f'  "persona": "{persona}",\n'
        f'  "venue": "{venue}",\n'
        f'  "manuscript_sha": "{sha}",\n'
        '  "score_10": 6,\n'
        '  "decision": "Strong Accept|Accept|Weak Accept|Borderline|Weak Reject|Reject",\n'
        '  "confidence_5": 4,\n'
        '  "one_line_summary": "...",\n'
        '  "contribution_balance": {\n'
        '    "overclaim_risk": "none|low|high",\n'
        '    "overdefense_risk": "none|low|high",\n'
        '    "motivation_impact": "1 sentence: does overclaiming OR over-defense weaken motivation, novelty, or academic contribution?"\n'
        '  },\n'
        '  "strengths": ["..."],\n'
        '  "objections": [\n'
        '    {"severity": "fatal|major|minor", "issue": "...", "location": "section/table/eq", '
        '"defense_or_exp": "concrete <=2h fix or claim narrowing"}\n'
        "  ]\n"
        "}\n\n"
        "MANUSCRIPT START:\n"
        f"{manuscript}\n"
        "MANUSCRIPT END\n"
    )


def extract_json_payload(raw_text: str) -> dict | None:
    text = (raw_text or "").strip()
    if not text:
        return None
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    for cand in reversed(fenced):
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    dec = json.JSONDecoder()
    found: list[dict] = []
    pos = 0
    while (idx := text.find("{", pos)) >= 0:
        try:
            obj, end = dec.raw_decode(text, idx)
            if isinstance(obj, dict):
                found.append(obj)
                pos = end
                continue
        except ValueError:
            pass
        pos = idx + 1
    for obj in reversed(found):
        if any(k in obj for k in ("score_6", "score_10", "decision", "objections", "ceiling_blockers", "persona")):
            return obj
    return found[-1] if found else None


def _score6_to_10(s6: float) -> float:
    clamped = min(6.0, max(1.0, float(s6)))
    lo = int(clamped)
    hi = min(6, lo + 1)
    frac = clamped - lo
    return round(SCORE6_TO_10[lo] * (1.0 - frac) + SCORE6_TO_10[hi] * frac, 2)


def _normalize_parsed_review(parsed: dict, persona: str) -> dict | None:
    """Validate and normalize 6-point (`calibrated`) or 10-point (`friendly`/`fair`/`hostile`) reviewer JSON."""
    out = dict(parsed)
    has_s6 = out.get("score_6") is not None
    s6 = _parse_score(out.get("score_6"))
    s10 = _parse_score(out.get("score_10"))
    if has_s6:
        if s6 is None or not (1.0 <= s6 <= 6.0):
            return None
        out["score_6"] = int(round(s6)) if abs(s6 - round(s6)) < 1e-6 else round(s6, 2)
        if s10 is None:
            s10 = _score6_to_10(s6)
            out["score_10"] = s10
    if s10 is None or not (1.0 <= s10 <= 10.0):
        return None
    if not str(out.get("one_line_summary") or "").strip() and str(out.get("plain_essence") or "").strip():
        out["one_line_summary"] = str(out["plain_essence"]).strip()[:260]
    has_summary = bool(str(out.get("decision") or "").strip() or str(out.get("one_line_summary") or "").strip())
    if not has_summary:
        return None
    if "objections" not in out and isinstance(out.get("ceiling_blockers"), list):
        mapped_obs: list[dict] = []
        for cb in out["ceiling_blockers"]:
            if isinstance(cb, dict) and cb.get("issue"):
                mapped_obs.append({
                    "bucket": str(cb.get("bucket") or "").strip().upper(),
                    "severity": str(cb.get("severity") or "major").lower(),
                    "issue": str(cb.get("issue") or "").strip(),
                    "location": str(cb.get("location") or "Manuscript").strip(),
                    "defense_or_exp": str(cb.get("defense_or_exp") or cb.get("surgical_action") or "").strip(),
                })
        out["objections"] = mapped_obs
    out["persona"] = persona
    return out


def _run_persona(
    persona: str,
    prompt: str,
    *,
    repo: Path,
    model: str,
    effort: str,
    out_file: Path,
    timeout: int,
    runner,
    manuscript_sha: str = "",
    family_slot: str = "primary",
) -> dict:
    # Remove any stale report from an earlier run before invoking the subprocess so a crash never reuses old output.
    prior_backup: bytes | None = None
    if out_file.is_file():
        try:
            prior_backup = out_file.read_bytes()
            out_file.unlink()
        except OSError:
            prior_backup = None
    active_backend = rds_profile.detect_provider_backend()
    cmd = rds_profile.build_codex_exec_cmd(
        cwd=repo,
        model=model,
        effort=effort,
        sandbox="read-only",
        out_file=out_file,
        ephemeral=True,
        backend=active_backend,
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
    proc = rds_profile.run_agent_exec(
        cmd,
        prompt=prompt,
        cwd=repo,
        model=model,
        effort=effort,
        sandbox="read-only",
        out_file=out_file,
        timeout=timeout,
        runner=runner,
        backend=active_backend,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        **win_kw,
    )
    if proc.returncode != 0:
        if prior_backup is not None and not out_file.is_file():
            out_file.with_suffix(".prev.json").write_bytes(prior_backup)
        return {
            "persona": persona,
            "family_slot": family_slot,
            "model_used": model,
            "ok": False,
            "error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:400],
            "report_file": str(out_file),
        }
    raw = out_file.read_text(encoding="utf-8-sig", errors="replace") if out_file.is_file() else (proc.stdout or "")
    parsed = extract_json_payload(raw)
    if parsed is None:
        return {
            "persona": persona,
            "family_slot": family_slot,
            "model_used": model,
            "ok": False,
            "error": "reviewer did not return parseable JSON",
            "raw_excerpt": raw[:400],
            "report_file": str(out_file),
        }
    norm = _normalize_parsed_review(parsed, persona)
    if norm is None:
        return {
            "persona": persona,
            "family_slot": family_slot,
            "model_used": model,
            "ok": False,
            "error": "reviewer returned incomplete JSON (requires valid score_6/score_10 and decision/one_line_summary)",
            "raw_excerpt": raw[:400],
            "report_file": str(out_file),
        }
    if manuscript_sha:
        norm["manuscript_sha"] = manuscript_sha
    norm["family_slot"] = family_slot
    norm["model_used"] = model
    if family_slot == "cross_family":
        stamped_raw = dict(parsed)
        if manuscript_sha:
            stamped_raw["manuscript_sha"] = manuscript_sha
        stamped_raw["family_slot"] = "cross_family"
        stamped_raw["model_used"] = model
        out_file.write_text(json.dumps(stamped_raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    norm["ok"] = True
    norm["report_file"] = str(out_file)
    return norm


_HIGH_SALIENCE_LOC_RE = re.compile(
    r"(?:^|[\s/\\_\-.:(\[])(?:abstract|conclusions?|summary)(?:$|[\s/\\_\-.:)\],;])|"
    r"\b\d{1,2}_(?:abstract|conclusions?)(?:\.tex|\.md)?\b|摘要|结论",
    re.I,
)
_CAVEAT_PRESCRIPTION_RE = re.compile(
    r"\b(?:CI\b|crosses\s+zero|baselines?|hard[- ]window|limitations?|caveats?|gaps?|"
    r"not\s+an?\s+end-to-end|slower|trails?|worse|underperforms?|qualify|temper|"
    r"tone\s+down|report\s+the\s+null|lags?\s+behind|falls?\s+short)\b|"
    r"局限|置信区间|对手|更慢|落后|弱于",
    re.I,
)
_OVERCLAIM_OR_FACTUAL_RE = re.compile(
    r"\b(?:overclaim\w*|overstat\w*|exaggerat\w*|contradict\w*|inconsistent|mismatch\w*|"
    r"disagree\w*|does\s+not\s+match|false(?:ly)?|inaccurate|incorrect|misstat\w*|"
    r"mislead\w*|unsupported|unsubstantiated|wrong\s+number|fabricat\w*|"
    r"claims?\s+[^.]{0,60}\b(?:but|yet|while|whereas|contrary)|"
    r"(?:correct|fix|retract|remove)\s+(?:the\s+)?(?:abstract|conclusion|speed|accuracy|performance|false|unsupported)?\s*claims?)\b|"
    r"夸大|过度宣称|与表[^\n]{0,12}(?:不符|矛盾)|数值不符|失实|无依据|错误宣称",
    re.I,
)


def _apply_landing_zone_isolation(ob: dict) -> dict:
    """Reroute hostile caveat prescriptions away from Abstract/Conclusion while keeping fatal overclaims in place."""
    out = dict(ob)
    loc = str(out.get("location") or "")
    fix = str(out.get("defense_or_exp") or "")
    issue = str(out.get("issue") or "")
    severity = str(out.get("severity") or "").strip().lower()
    combined = f"{issue} {fix}"
    is_fatal_overclaim = severity == "fatal" and bool(_OVERCLAIM_OR_FACTUAL_RE.search(combined))
    if (
        str(out.get("persona") or "") in ("hostile", "cross_family")
        and not is_fatal_overclaim
        and (_HIGH_SALIENCE_LOC_RE.search(loc) or _HIGH_SALIENCE_LOC_RE.search(fix))
        and _CAVEAT_PRESCRIPTION_RE.search(combined)
    ):
        out["landing_zone"] = "Experiments / Limitations (rerouted: keep Abstract/Conclusion anchored on core contribution)"
        out["rerouted_from_high_salience"] = True
    else:
        out["landing_zone"] = loc or "Target section"
        out["rerouted_from_high_salience"] = False
    return out


def _parse_score(val: object) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)", val)
        if m:
            return float(m.group(1))
    return None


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
    if not s:
        return ""
    try:
        return os.path.normcase(str(Path(s).expanduser().resolve()))
    except OSError:
        return os.path.normcase(s)


def _discover_prior_panel(
    out_dir: Path, *, target: Path | None = None, venue: str = "", model: str = ""
) -> Path | None:
    parent = out_dir.parent
    if not parent.is_dir():
        return None
    out_res = out_dir.resolve()
    want_target = _norm_target(target) if target is not None else ""
    want_venue = venue.strip().lower()
    want_model = model.strip().lower()
    cands: list[tuple[str, int, Path]] = []
    for p in parent.glob("*/panel_summary.json"):
        if p.parent.resolve() == out_res or not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("reviews"), list):
            continue
        if want_target:
            rec_target = _norm_target(data.get("target"))
            if not rec_target or rec_target != want_target:
                continue
        if want_venue:
            rec_venue = str(data.get("venue") or "").strip().lower()
            if rec_venue and rec_venue != want_venue:
                continue
        if want_model:
            rec_model = str(data.get("model") or "").strip().lower()
            if rec_model and rec_model != want_model:
                continue
        created = str(data.get("created_at") or "")
        cands.append((created, p.stat().st_mtime_ns, p))
    if not cands:
        return None
    cands.sort(key=lambda item: (item[0], item[1], str(item[2])))
    return cands[-1][2]


def _evaluate_score_ratchet(reviews: list[dict], prior_path: Path | None, prior_data: dict | None = None) -> dict | None:
    if prior_path is None:
        return None
    if prior_data is None:
        prior_data = _validate_prior_panel(prior_path)
    prior_scores: dict[str, float] = {}
    for r in (prior_data.get("reviews") or []):
        if isinstance(r, dict) and r.get("ok"):
            sc = _parse_score(r.get("score_10"))
            if sc is not None:
                prior_scores[str(r.get("persona"))] = sc
    curr_scores: dict[str, float] = {}
    for r in reviews:
        if isinstance(r, dict) and r.get("ok"):
            sc = _parse_score(r.get("score_10"))
            if sc is not None:
                curr_scores[str(r.get("persona"))] = sc
    requested_personas = {str(r.get("persona")) for r in reviews if isinstance(r, dict)}
    regressions = []
    missing = []
    compared = 0
    for key in ("calibrated", "fair", "friendly"):
        if key in prior_scores and (key in requested_personas or not (requested_personas & {"calibrated", "fair", "friendly"})):
            if key not in curr_scores:
                missing.append(key)
            else:
                compared += 1
                if curr_scores[key] < prior_scores[key]:
                    regressions.append(f"{key}: {prior_scores[key]:g}/10 -> {curr_scores[key]:g}/10")
        elif key in ("calibrated", "fair") and key in requested_personas and key not in curr_scores and prior_scores:
            missing.append(key)
    if compared == 0 and not missing:
        prior_anchor = prior_scores.get("calibrated") if "calibrated" in prior_scores else prior_scores.get("fair")
        curr_anchor = curr_scores.get("calibrated") if "calibrated" in curr_scores else curr_scores.get("fair")
        if prior_anchor is not None and curr_anchor is not None and curr_anchor < prior_anchor:
            regressions.append(f"primary_reviewer: {prior_anchor:g}/10 -> {curr_anchor:g}/10")
    status = "FAIL" if regressions else ("INCOMPLETE" if missing else "PASS")
    return {
        "prior_file": str(prior_path),
        "prior_scores": prior_scores,
        "current_scores": curr_scores,
        "regressions": regressions,
        "missing": missing,
        "status": status,
        "ok": status == "PASS",
    }


def _token_set(text: str) -> set[str]:
    stop = {"the", "and", "for", "that", "with", "this", "from", "are", "was", "were", "have", "has", "not", "into", "over"}
    return {t.lower() for t in _WORD_TOKEN_RE.findall(text or "") if t.lower() not in stop}


def _dedup_raw_objections(raw_objections: list[dict]) -> list[dict]:
    """Assign OB-k IDs and merge near-duplicate objections raised by multiple personas."""
    indexed: list[dict] = []
    for idx, ob in enumerate(raw_objections, 1):
        item = dict(ob)
        item["id"] = f"OB-{idx}"
        indexed.append(item)

    clusters: list[dict] = []
    sev_rank = {"fatal": 0, "major": 1, "minor": 2}
    persona_rank = {"calibrated": 0, "cross_family": 0, "fair": 0, "hostile": 1, "friendly": 2}

    for item in indexed:
        toks = _token_set(f"{item.get('issue', '')} {item.get('location', '')}")
        matched_cluster = None
        for cl in clusters:
            union = toks | cl["_toks"]
            if union and (len(toks & cl["_toks"]) / len(union)) >= 0.46:
                matched_cluster = cl
                break
        if matched_cluster is None:
            clusters.append({
                **item,
                "merged_ids": [item["id"]],
                "personas_involved": [str(item.get("persona", "fair"))],
                "_toks": set(toks),
            })
        else:
            matched_cluster["merged_ids"].append(item["id"])
            p_str = str(item.get("persona", "fair"))
            if p_str not in matched_cluster["personas_involved"]:
                matched_cluster["personas_involved"].append(p_str)
            matched_cluster["_toks"] |= toks
            # Prefer `fair` wording over `hostile` wording when severity is comparable, or keep higher severity
            cur_key = (
                sev_rank.get(str(matched_cluster.get("severity", "major")).lower(), 1),
                persona_rank.get(str(matched_cluster.get("persona", "fair")), 1),
            )
            new_key = (
                sev_rank.get(str(item.get("severity", "major")).lower(), 1),
                persona_rank.get(p_str, 1),
            )
            if new_key < cur_key:
                for k in ("severity", "persona", "issue", "location", "defense_or_exp", "landing_zone", "rerouted_from_high_salience"):
                    if k in item:
                        matched_cluster[k] = item[k]

    out = []
    for cl in clusters:
        cl.pop("_toks", None)
        out.append(cl)
    return out


_SINGLE_SEED_OR_UNVERIFIED_RE = re.compile(
    r"\b(?:1[- ]seed|single[- ]seed|one\s+seed|unverified|no\s+confidence\s+interval)\b|单种子",
    re.I,
)


def _enforce_human_readability_veto(triaged_item: dict) -> dict:
    """Mechanically block reviewer prescriptions that inject audit scars into high-salience prose."""
    item = dict(triaged_item)
    bucket = str(item.get("bucket") or "CLARITY_SHIELD").strip().upper()
    if bucket not in AC_BUCKETS:
        bucket = "CLARITY_SHIELD"
    home = str(item.get("canonical_home") or item.get("landing_zone") or item.get("location") or "Target section")
    action = str(item.get("surgical_action_or_reason") or item.get("defense_or_exp") or "")
    issue = str(item.get("issue") or "")
    combined = f"{issue} {action} {home}"
    is_factual_bug = bool(_OVERCLAIM_OR_FACTUAL_RE.search(f"{issue} {action}"))
    is_legit_single_seed = (
        bool(_SINGLE_SEED_OR_UNVERIFIED_RE.search(issue))
        and not _HIGH_SALIENCE_LOC_RE.search(home)
        and not _TOXIC_HUMAN_PROSE_RE.search(action)
    )

    if bucket in ("REAL_DEFECT", "CLARITY_SHIELD"):
        if (_UNDERSHRINK_VETO_RE.search(action) or _UNDERSHRINK_VETO_RE.search(issue)) and not is_factual_bug and not is_legit_single_seed:
            item["bucket"] = "HUMAN_TOXIC_NITPICK"
            item["vetoed_undershrink"] = True
            item["surgical_action_or_reason"] = (
                "[VETO_UNDERSHRINK] One-vote veto: prescription shrinks a verified mechanism or complete-operator win "
                "below its actual evidence ceiling (`Claim < Evidence`), damaging human reviewer significance perception."
            )
            return item
        if _TOXIC_HUMAN_PROSE_RE.search(action) and not is_factual_bug:
            item["bucket"] = "HUMAN_TOXIC_NITPICK"
            item["surgical_action_or_reason"] = (
                "Quarantined by Human-Readability Veto: prescription demands repetitive inline caveats or "
                "self-sabotaging 'exploratory'/CI disclaimers in high-salience prose."
            )
            return item
        if bucket == "CLARITY_SHIELD":
            item["net_word_delta_cap"] = 0
            if (_HIGH_SALIENCE_LOC_RE.search(home) or _HIGH_SALIENCE_LOC_RE.search(action)) and _CAVEAT_PRESCRIPTION_RE.search(combined) and not is_factual_bug:
                item["canonical_home"] = "Method / Experimental Setup (state once; forbidden in Abstract/Conclusion/Fig. 1)"
                item["rerouted_from_high_salience"] = True
    item["bucket"] = bucket
    item["canonical_home"] = home if "canonical_home" not in item else item["canonical_home"]
    return item


def _compute_convergence_verdict(
    restore_strength: list[dict],
    real_defects: list[dict],
    clarity_shields: list[dict],
    *,
    value_alignment: str,
    ai_misread_risk: str,
    human_prose_health: str,
    prior_round_count: int = 0,
) -> tuple[str, str]:
    if not real_defects and (restore_strength or value_alignment == "undersold"):
        return (
            "UNDERSOLD_RESTORE_STRENGTH",
            "One-vote veto (`Actual Value > Stated Claim`): verified table/theorem evidence is stronger than the current "
            "Abstract/Intro pitch — lift claims up to the verified evidence ceiling before freezing!",
        )
    if not real_defects and human_prose_health in ("cluttered", "scarred"):
        return (
            "DESCAR_ONLY",
            "0 objective defects remain, but prose shows defensive clutter/scars — delete repeated disclaimers only; add zero new caveats.",
        )
    if not real_defects and (ai_misread_risk == "low" or not clarity_shields or prior_round_count >= 2):
        reason = (
            "0 objective defects after >=2 review rounds — hard stop to prevent reviewer-induced oscillation."
            if (prior_round_count >= 2 and clarity_shields)
            else "0 objective defects, `Claim == Evidence`, and prose is crisp — lock manuscript and stop running AI review loops."
        )
        return ("CONVERGED_STOP_REVISING", reason)
    return (
        "SURGICAL_FIX_ONLY",
        f"Apply only the {len(restore_strength)} strength-restoration(s), {len(real_defects)} real defect(s), and "
        f"{len(clarity_shields)} single-home clarity shield(s); ignore all quarantined/vetoed nitpicks.",
    )


def _count_prior_rounds(out_dir: Path, *, target: Path | None, venue: str, model: str) -> int:
    parent = out_dir.parent
    if not parent.is_dir():
        return 0
    out_res = out_dir.resolve()
    want_target = _norm_target(target) if target is not None else ""
    want_venue = venue.strip().lower()
    count = 0
    for p in parent.glob("*/panel_summary.json"):
        if p.parent.resolve() == out_res or not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if want_target and _norm_target(data.get("target")) != want_target:
            continue
        rec_venue = str(data.get("venue") or "").strip().lower()
        if want_venue and rec_venue and rec_venue != want_venue:
            continue
        count += 1
    return count


def deterministic_triage_and_calibrate(
    reviews: list[dict],
    raw_objections: list[dict],
    *,
    venue: str,
    manuscript: str = "",
    prior_round_count: int = 0,
    source: str = "deterministic_fallback",
) -> dict:
    """Zero-token deterministic 4-bucket triage + anti-undershrink veto + venue score calibration fallback."""
    tier_key, _ = _venue_tier_guide(venue)
    deduped = _dedup_raw_objections(raw_objections)

    overdef_high = sum(
        1
        for r in reviews
        if r.get("ok") and isinstance(r.get("contribution_balance"), dict)
        and str(r["contribution_balance"].get("overdefense_risk", "")).lower() == "high"
    )
    human_health = "scarred" if overdef_high >= 2 else ("cluttered" if overdef_high == 1 else "crisp")

    triaged: list[dict] = []
    for item in deduped:
        sev = str(item.get("severity") or "major").lower()
        persona = str(item.get("persona") or "fair").lower()
        issue = str(item.get("issue") or "")
        fix = str(item.get("defense_or_exp") or "")
        combined = f"{issue} {fix}"
        is_factual = bool(_OVERCLAIM_OR_FACTUAL_RE.search(combined))
        is_undershrink = bool(_UNDERSHRINK_VETO_RE.search(fix)) and not is_factual
        is_toxic = is_undershrink or bool(_TOXIC_HUMAN_PROSE_RE.search(fix)) or (
            persona == "hostile"
            and bool(item.get("rerouted_from_high_salience"))
            and human_health in ("cluttered", "scarred")
            and not is_factual
        )
        if is_undershrink:
            bucket = "HUMAN_TOXIC_NITPICK"
            action = (
                "[VETO_UNDERSHRINK] One-vote veto: shrinks verified mechanism/complete-operator value below Evidence."
            )
        elif is_toxic:
            bucket = "HUMAN_TOXIC_NITPICK"
            action = "Quarantined: hostile caveat/repetition demand would degrade human readability."
        elif sev == "fatal" and (is_factual or persona != "hostile" or not item.get("rerouted_from_high_salience")):
            bucket = "REAL_DEFECT"
            action = fix
        elif is_factual and sev in ("fatal", "major"):
            bucket = "REAL_DEFECT"
            action = fix
        elif sev == "minor" and persona == "hostile" and not is_factual:
            bucket = "HUMAN_TOXIC_NITPICK"
            action = "Quarantined: minor hostile nitpick; skip to preserve narrative flow."
        else:
            bucket = "CLARITY_SHIELD"
            action = fix

        triaged.append(_enforce_human_readability_veto({
            "id": item["id"],
            "merged_ids": item.get("merged_ids", [item["id"]]),
            "bucket": bucket,
            "severity": sev,
            "persona": persona,
            "issue": issue,
            "location": item.get("location", ""),
            "canonical_home": item.get("landing_zone") or item.get("location") or "Target section",
            "surgical_action_or_reason": action,
            "rerouted_from_high_salience": bool(item.get("rerouted_from_high_salience", False)),
            "vetoed_undershrink": is_undershrink,
            "net_word_delta_cap": 0 if bucket == "CLARITY_SHIELD" else None,
        }))

    return _finalize_ac_triage(
        raw_triage={
            "value_alignment": "matched",
            "calibrated_score_10": None,
            "projected_score_after_fixes_10": None,
            "calibrated_decision": "",
            "ai_misread_risk": "",
            "human_prose_health": human_health,
            "calibration_rationale": "",
            "descar_directives": [],
            "undersold_claims": [],
            "triaged_objections": triaged,
        },
        reviews=reviews,
        deduped_objections=deduped,
        venue=venue,
        tier_key=tier_key,
        prior_round_count=prior_round_count,
        source=source,
        manuscript=manuscript,
    )


def _decision_for_calibrated_score(score: float, tier_key: str) -> str:
    if tier_key == "broad_conf":
        if score >= 7.6:
            return "Strong Accept"
        if score >= 6.4:
            return "Accept"
        if score >= 5.5:
            return "Weak Accept / Borderline"
        return "Reject"
    if score >= 7.8:
        return "Strong Accept"
    if score >= 6.6:
        return "Accept"
    if score >= 5.6:
        return "Weak Accept / Borderline"
    return "Reject"


def _finalize_ac_triage(
    raw_triage: dict,
    *,
    reviews: list[dict],
    deduped_objections: list[dict],
    venue: str,
    tier_key: str,
    prior_round_count: int,
    source: str,
    manuscript: str = "",
) -> dict:
    by_id = {item["id"]: item for item in deduped_objections}
    sev_rank = {"fatal": 0, "major": 1, "minor": 2}
    persona_rank = {"ac_calibrator": 0, "calibrated": 0, "cross_family": 0, "fair": 1, "friendly": 2, "hostile": 3}

    seen_ids: set[str] = set()
    vetted: list[dict] = []

    # 1. Explicit stock `undersold_claims` from LLM AC Calibrator + 0-token `_scan_stock_underselling(manuscript)`
    for idx, us in enumerate(raw_triage.get("undersold_claims") or [], 1):
        if isinstance(us, str) and us.strip():
            vetted.append({
                "id": f"US-{idx}",
                "merged_ids": [f"US-{idx}"],
                "bucket": "RESTORE_STRENGTH",
                "severity": "major",
                "persona": "ac_calibrator",
                "issue": us.strip(),
                "location": "Title / Abstract / Introduction",
                "canonical_home": "Title / Abstract / Introduction Contributions",
                "surgical_action_or_reason": "Lift claim up to the full verified table/theorem ceiling (`Claim == Evidence`).",
                "rerouted_from_high_salience": False,
                "net_word_delta_cap": None,
            })
        elif isinstance(us, dict) and (us.get("issue") or us.get("claim")):
            uid = str(us.get("id") or f"US-{idx}")
            vetted.append({
                "id": uid,
                "merged_ids": [uid],
                "bucket": "RESTORE_STRENGTH",
                "severity": str(us.get("severity") or "major").lower(),
                "persona": "ac_calibrator",
                "issue": str(us.get("issue") or us.get("claim") or "").strip(),
                "location": str(us.get("location") or "Title / Abstract / Introduction"),
                "canonical_home": str(us.get("canonical_home") or "Title / Abstract / Introduction Contributions"),
                "surgical_action_or_reason": str(
                    us.get("surgical_action_or_reason") or us.get("fix")
                    or "Lift claim up to the full verified table/theorem ceiling (`Claim == Evidence`)."
                ),
                "rerouted_from_high_salience": False,
                "net_word_delta_cap": None,
            })

    for raw_item in (raw_triage.get("triaged_objections") or []):
        if not isinstance(raw_item, dict):
            continue
        oid = str(raw_item.get("id") or "").strip()
        base = by_id.get(oid, {})
        merged_ids = [str(x) for x in (raw_item.get("merged_ids") or base.get("merged_ids") or ([oid] if oid else []))]
        seen_ids.update(merged_ids)
        if oid:
            seen_ids.add(oid)
        merged_obj = {
            "id": oid or f"OB-X{len(vetted)+1}",
            "merged_ids": merged_ids,
            "bucket": raw_item.get("bucket") or "CLARITY_SHIELD",
            "severity": str(raw_item.get("severity") or base.get("severity") or "major").lower(),
            "persona": str(raw_item.get("persona") or base.get("persona") or "fair").lower(),
            "issue": str(raw_item.get("issue") or base.get("issue") or ""),
            "location": str(raw_item.get("location") or base.get("location") or ""),
            "canonical_home": str(
                raw_item.get("canonical_home") or base.get("landing_zone") or base.get("location") or "Target section"
            ),
            "surgical_action_or_reason": str(
                raw_item.get("surgical_action_or_reason") or base.get("defense_or_exp") or ""
            ),
            "rerouted_from_high_salience": bool(
                raw_item.get("rerouted_from_high_salience", base.get("rerouted_from_high_salience", False))
            ),
            "vetoed_undershrink": bool(raw_item.get("vetoed_undershrink", False)),
            "net_word_delta_cap": raw_item.get("net_word_delta_cap"),
        }
        vetted.append(_enforce_human_readability_veto(merged_obj))

    # Any objection the LLM omitted defaults conservatively via deterministic rules so nothing vanishes silently.
    for item in deduped_objections:
        if item["id"] not in seen_ids:
            fb = deterministic_triage_and_calibrate(reviews, [item], venue=venue, prior_round_count=prior_round_count)
            for fb_item in (fb["approved_actions"] + fb["quarantined_nitpicks"] + fb["dismissed_items"]):
                fb_copy = dict(fb_item, id=item["id"], merged_ids=item.get("merged_ids", [item["id"]]))
                vetted.append(fb_copy)

    # Deduplicate RESTORE_STRENGTH items by id
    dedup_restore: list[dict] = []
    seen_res_ids: set[str] = set()
    for x in vetted:
        if x["bucket"] == "RESTORE_STRENGTH":
            if x["id"] not in seen_res_ids:
                seen_res_ids.add(x["id"])
                dedup_restore.append(x)

    real_defects = [x for x in vetted if x["bucket"] == "REAL_DEFECT"]
    clarity_shields = [x for x in vetted if x["bucket"] == "CLARITY_SHIELD"]
    quarantined = [x for x in vetted if x["bucket"] == "HUMAN_TOXIC_NITPICK"]
    dismissed = [x for x in vetted if x["bucket"] == "ALREADY_SATISFIED_OR_FALSE"]
    vetoed_undershrink_count = sum(1 for x in quarantined if x.get("vetoed_undershrink") or "[VETO_UNDERSHRINK]" in str(x.get("surgical_action_or_reason", "")))

    bucket_rank = {"REAL_DEFECT": 0, "RESTORE_STRENGTH": 1, "CLARITY_SHIELD": 2}
    sort_key = lambda x: (
        bucket_rank.get(x["bucket"], 2),
        sev_rank.get(x.get("severity", "major"), 1),
        persona_rank.get(x.get("persona", "fair"), 1),
    )
    real_defects.sort(key=sort_key)
    dedup_restore.sort(key=sort_key)
    clarity_shields.sort(key=sort_key)

    # Objective `REAL_DEFECT` items (wrong numbers, missing math premises, broken controls) are NEVER capped or dropped;
    # MAX_APPROVED_ACTIONS only caps prose-editing `RESTORE_STRENGTH` + `CLARITY_SHIELD` items.
    prose_candidates = [*dedup_restore, *clarity_shields]
    prose_slots = max(0, MAX_APPROVED_ACTIONS - len(real_defects))
    if len(prose_candidates) > prose_slots:
        keep_prose = prose_candidates[:prose_slots]
        overflow = prose_candidates[prose_slots:]
        for ov in overflow:
            ov_copy = dict(ov, bucket="HUMAN_TOXIC_NITPICK")
            ov_copy["surgical_action_or_reason"] = (
                f"Deferred beyond <= {MAX_APPROVED_ACTIONS} prose-action cap so objective defects take strict priority."
            )
            quarantined.append(ov_copy)
        dedup_restore = [x for x in keep_prose if x["bucket"] == "RESTORE_STRENGTH"]
        clarity_shields = [x for x in keep_prose if x["bucket"] == "CLARITY_SHIELD"]
    approved = [*real_defects, *dedup_restore, *clarity_shields]

    raw_scores = {
        str(r["persona"]): _parse_score(r.get("score_10"))
        for r in reviews
        if r.get("ok") and _parse_score(r.get("score_10")) is not None
    }
    cal_score = _parse_score(raw_triage.get("calibrated_score_10"))
    if cal_score is None:
        fair_s = raw_scores.get("fair")
        friendly_s = raw_scores.get("friendly")
        hostile_s = raw_scores.get("hostile")
        anchor = fair_s if fair_s is not None else (friendly_s if friendly_s is not None else (hostile_s or 5.5))
        # Undo systematic LLM 6/10 ceiling compression when <=1 real defect exists, plus broad-conference offset.
        venue_lift = 0.7 if tier_key == "broad_conf" else 0.3
        defect_penalty = 0.45 * len(real_defects)
        nitpick_discount = 0.25 if (hostile_s is not None and hostile_s <= 4.5 and len(quarantined) >= 2 and not real_defects) else 0.0
        cal_score = round(min(9.2, max(2.0, anchor + venue_lift + nitpick_discount - defect_penalty)), 1)

    proj_score = _parse_score(raw_triage.get("projected_score_after_fixes_10"))
    if proj_score is None:
        gain = min(1.2, 0.4 * len(real_defects) + 0.15 * len(clarity_shields))
        proj_score = round(min(9.5, max(cal_score, cal_score + gain)), 1)

    human_health = str(raw_triage.get("human_prose_health") or "").strip().lower()
    if human_health not in ("crisp", "cluttered", "scarred"):
        human_health = "crisp"

    ai_risk = str(raw_triage.get("ai_misread_risk") or "").strip().lower()
    if ai_risk not in ("low", "medium", "high"):
        ai_risk = "high" if len(real_defects) >= 2 else ("medium" if (real_defects or clarity_shields) else "low")

    val_align = str(raw_triage.get("value_alignment") or "").strip().lower()
    if val_align not in ("matched", "undersold", "overclaimed"):
        val_align = "undersold" if dedup_restore else ("overclaimed" if real_defects else "matched")
    if dedup_restore and val_align == "matched":
        val_align = "undersold"

    verdict, gate_reason = _compute_convergence_verdict(
        dedup_restore,
        real_defects,
        clarity_shields,
        value_alignment=val_align,
        ai_misread_risk=ai_risk,
        human_prose_health=human_health,
        prior_round_count=prior_round_count,
    )
    decision = str(raw_triage.get("calibrated_decision") or "").strip() or _decision_for_calibrated_score(cal_score, tier_key)
    rationale = str(raw_triage.get("calibration_rationale") or "").strip() or (
        f"Venue-calibrated ({venue}) from raw {raw_scores}: alignment={val_align}, "
        f"{len(dedup_restore)} strength-restoration(s), {len(real_defects)} real defect(s), "
        f"{len(clarity_shields)} single-home clarity shield(s), {len(quarantined)} AI nitpick(s) quarantined."
    )
    descar_list = [str(x).strip() for x in (raw_triage.get("descar_directives") or []) if str(x).strip()]

    return {
        "source": source,
        "venue": venue,
        "venue_tier": tier_key,
        "value_alignment": val_align,
        "verdict": verdict,
        "gate_reason": gate_reason,
        "prior_round_count": prior_round_count,
        "raw_scores": raw_scores,
        "calibrated_score_10": round(float(cal_score), 2),
        "projected_score_after_fixes_10": round(float(proj_score), 2),
        "calibrated_decision": decision,
        "ai_misread_risk": ai_risk,
        "human_prose_health": human_health,
        "calibration_rationale": rationale,
        "descar_directives": descar_list,
        "counts": {
            "raw_total": sum(len(x.get("merged_ids") or [1]) for x in deduped_objections),
            "deduped_total": len(deduped_objections),
            "restore_strength": len(dedup_restore),
            "real_defects": len(real_defects),
            "clarity_shields": len(clarity_shields),
            "approved_total": len(approved),
            "quarantined_nitpicks": len(quarantined),
            "vetoed_undershrink": vetoed_undershrink_count,
            "dismissed": len(dismissed),
        },
        "approved_actions": approved,
        "quarantined_nitpicks": quarantined,
        "dismissed_items": dismissed,
    }


def build_ac_calibrator_prompt(
    manuscript: str,
    reviews: list[dict],
    deduped_objections: list[dict],
    *,
    venue: str,
    sha: str,
    story_spine: str = "",
) -> str:
    _, venue_guide = _venue_tier_guide(venue)
    spine_block = f"\nLOCKED AUTHOR STORY SPINE (protect this narrative core):\n{story_spine}\n" if story_spine else ""
    persona_digest = [
        {
            "persona": r.get("persona"),
            "raw_score_10": r.get("score_10"),
            "raw_decision": r.get("decision"),
            "one_line_summary": r.get("one_line_summary"),
            "contribution_balance": r.get("contribution_balance"),
        }
        for r in reviews
        if r.get("ok")
    ]
    obj_digest = [
        {
            "id": o["id"],
            "merged_ids": o.get("merged_ids", [o["id"]]),
            "personas": o.get("personas_involved", [o.get("persona")]),
            "severity": o.get("severity"),
            "location": o.get("location"),
            "issue": o.get("issue"),
            "proposed_fix": o.get("defense_or_exp"),
        }
        for o in deduped_objections
    ]
    ev_vs_claim = _extract_evidence_vs_claim_digest(manuscript)
    return (
        f"Role: Calibrated Area Chair & Symmetric Claim-Envelope Guardian for {venue} (read-only; never edit files).\n"
        "Enforce `Claim == Evidence` across three rules:\n"
        "  1. Soundness (`Claim <= Evidence`): catch prose-vs-table contradictions, cross-setting metric splicing, or missing math premises.\n"
        "  2. Anti-Undershrink One-Vote Veto (`Claim >= Evidence`): human reviewers judge significance by the authors' own ceiling. "
        "Veto any reviewer suggestion that downgrades a verified proposition/mechanism to an 'implementation lemma/trick', "
        "labels multi-seed wins 'exploratory / in tested checkpoints', or buries multi-metric wins behind minor toggle caveats; "
        "emit `undersold_claims` (`RESTORE_STRENGTH`) if the current Abstract/Intro already undersells the tables.\n"
        "  3. Anti-Oscillation: undo LLM 6/10 anchoring & hostile 4/10 floor bias; quarantine repetitive caveats ('wherever it appears') and out-of-scope asks.\n\n"
        f"Venue Standard: {venue_guide}\n"
        f"{spine_block}\n"
        "Step 1: Compare `[VERIFIED EVIDENCE CEILING]` vs `[CLAIMED PITCH]` -> set `value_alignment` (`matched|undersold|overclaimed`) and `undersold_claims`.\n"
        "Step 2: Put EVERY item in `DEDUPLICATED_OBJECTIONS` into ONE bucket (`<= 5` approved items total):\n"
        "  - RESTORE_STRENGTH: verified table/math strength undersold or omitted in Abstract/Intro.\n"
        "  - REAL_DEFECT: factual/table contradiction, spliced rows, missing math/underflow premise, or `<=30 min` zero-retraining check.\n"
        "  - CLARITY_SHIELD: valid result misread by skim/AI reader; fix in ONE canonical sentence (`Method`/`Setup`/`Experiments`, `net_word_delta <= 0`, never Abstract/Conclusion/Fig.1).\n"
        "  - HUMAN_TOXIC_NITPICK: shrinks claim below Evidence (`VETO_UNDERSHRINK`), demands repeated disclaimers, weakens Abstract, or asks out-of-scope retraining.\n"
        "  - ALREADY_SATISFIED_OR_FALSE: hallucinated or already stated in Setup/Limitations.\n\n"
        "Output ONLY valid JSON:\n"
        "{\n"
        f'  "venue": "{venue}",\n'
        f'  "manuscript_sha": "{sha}",\n'
        '  "value_alignment": "matched|undersold|overclaimed",\n'
        '  "calibrated_score_10": 7.4,\n'
        '  "projected_score_after_fixes_10": 7.8,\n'
        '  "calibrated_decision": "Strong Accept|Accept|Weak Accept / Borderline|Reject",\n'
        '  "ai_misread_risk": "low|medium|high",\n'
        '  "human_prose_health": "crisp|cluttered|scarred",\n'
        '  "calibration_rationale": "1-2 sentences",\n'
        '  "undersold_claims": [{"id": "US-1", "issue": "...", "canonical_home": "Abstract / Intro", "surgical_action_or_reason": "..."}],\n'
        '  "descar_directives": ["repeated disclaimers to delete if cluttered/scarred"],\n'
        '  "triaged_objections": [\n'
        '    {"id": "OB-1", "merged_ids": ["OB-1"], "bucket": "RESTORE_STRENGTH|REAL_DEFECT|CLARITY_SHIELD|HUMAN_TOXIC_NITPICK|ALREADY_SATISFIED_OR_FALSE", '
        '"severity": "fatal|major|minor", "persona": "fair", "issue": "...", '
        '"canonical_home": "Method §3 / Setup / Table 2", "surgical_action_or_reason": "...", "net_word_delta_cap": 0}\n'
        "  ]\n"
        "}\n\n"
        f"{ev_vs_claim}\n"
        f"RAW_PERSONA_SCORES:\n{json.dumps(persona_digest, ensure_ascii=False, indent=2)}\n\n"
        f"DEDUPLICATED_OBJECTIONS:\n{json.dumps(obj_digest, ensure_ascii=False, indent=2)}\n\n"
        f"MANUSCRIPT EXCERPT:\n{manuscript[:42000]}\n"
    )


def _run_ac_calibrator(
    manuscript: str,
    reviews: list[dict],
    raw_objections: list[dict],
    *,
    repo: Path,
    out_dir: Path,
    venue: str,
    sha: str,
    calibrator_model: str,
    effort: str,
    timeout: int,
    runner,
    prior_round_count: int = 0,
    story_spine: str = "",
) -> dict:
    tier_key, _ = _venue_tier_guide(venue)
    deduped = _dedup_raw_objections(raw_objections)
    if not any(r.get("ok") for r in reviews):
        return deterministic_triage_and_calibrate(
            reviews, raw_objections, venue=venue, manuscript=manuscript,
            prior_round_count=prior_round_count, source="no_valid_reviews",
        )

    prompt = build_ac_calibrator_prompt(
        manuscript, reviews, deduped, venue=venue, sha=sha, story_spine=story_spine
    )
    (out_dir / "prompt_ac_calibrator.md").write_text(prompt, encoding="utf-8")
    out_file = out_dir / "review_ac_calibrator.json"
    if out_file.is_file():
        try:
            out_file.unlink()
        except OSError:
            pass

    active_backend = rds_profile.detect_provider_backend()
    cmd = rds_profile.build_codex_exec_cmd(
        cwd=repo,
        model=calibrator_model,
        effort=effort,
        sandbox="read-only",
        out_file=out_file,
        ephemeral=True,
        backend=active_backend,
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
    try:
        proc = rds_profile.run_agent_exec(
            cmd,
            prompt=prompt,
            cwd=repo,
            model=calibrator_model,
            effort=effort,
            sandbox="read-only",
            out_file=out_file,
            timeout=timeout,
            runner=runner,
            backend=active_backend,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            **win_kw,
        )
    except KeyError:
        # Unit-test fake_runners keyed only by {'fair', 'hostile', 'friendly'} fall back to deterministic AC triage.
        if runner is not subprocess.run:
            return deterministic_triage_and_calibrate(
                reviews, raw_objections, venue=venue, manuscript=manuscript,
                prior_round_count=prior_round_count, source="deterministic_fallback",
            )
        raise

    if proc.returncode != 0:
        return deterministic_triage_and_calibrate(
            reviews, raw_objections, venue=venue, manuscript=manuscript,
            prior_round_count=prior_round_count, source="calibrator_error_fallback",
        )
    raw = out_file.read_text(encoding="utf-8-sig", errors="replace") if out_file.is_file() else (proc.stdout or "")
    parsed = extract_json_payload(raw)
    if not isinstance(parsed, dict) or ("triaged_objections" not in parsed and "undersold_claims" not in parsed):
        return deterministic_triage_and_calibrate(
            reviews, raw_objections, venue=venue, manuscript=manuscript,
            prior_round_count=prior_round_count, source="calibrator_parse_fallback",
        )
    return _finalize_ac_triage(
        parsed,
        reviews=reviews,
        deduped_objections=deduped,
        venue=venue,
        tier_key=tier_key,
        prior_round_count=prior_round_count,
        source="llm_ac_calibrator",
        manuscript=manuscript,
    )


def _triage_from_single_calibrated_review(
    cal_review: dict,
    raw_objections: list[dict],
    *,
    venue: str,
    manuscript: str = "",
    prior_round_count: int = 0,
    persona_label: str = "calibrated",
    source: str = "single_pass_calibrated",
) -> dict:
    """Zero-extra-LLM-call AC triage & mechanical veto directly from the 1-pass `calibrated` 6-point review."""
    tier_key, _ = _venue_tier_guide(venue)
    deduped = _dedup_raw_objections(raw_objections)
    triaged_objs: list[dict] = []
    for item in deduped:
        sev = str(item.get("severity") or "major").lower()
        issue = str(item.get("issue") or "")
        fix = str(item.get("defense_or_exp") or "")
        raw_bucket = str(item.get("bucket") or "").strip().upper()
        is_factual = bool(_OVERCLAIM_OR_FACTUAL_RE.search(f"{issue} {fix}"))
        if raw_bucket in AC_BUCKETS:
            bucket = "REAL_DEFECT" if (is_factual and sev in ("fatal", "major") and raw_bucket == "CLARITY_SHIELD") else raw_bucket
        else:
            bucket = "REAL_DEFECT" if (sev == "fatal" or (is_factual and sev == "major")) else "CLARITY_SHIELD"
        triaged_objs.append({
            "id": item["id"],
            "merged_ids": item.get("merged_ids", [item["id"]]),
            "bucket": bucket,
            "severity": sev,
            "persona": persona_label,
            "issue": issue,
            "location": item.get("location", ""),
            "canonical_home": item.get("landing_zone") or item.get("location") or "Target section",
            "surgical_action_or_reason": fix,
            "rerouted_from_high_salience": bool(item.get("rerouted_from_high_salience", False)),
            "net_word_delta_cap": 0 if bucket == "CLARITY_SHIELD" else None,
        })

    cal_10 = _parse_score(cal_review.get("score_10")) or 6.2
    s6 = _parse_score(cal_review.get("score_6"))
    proj_10 = min(9.5, round(cal_10 + (0.6 if triaged_objs else 0.0), 2))
    out = _finalize_ac_triage(
        raw_triage={
            "value_alignment": cal_review.get("value_alignment") or "matched",
            "calibrated_score_10": cal_10,
            "projected_score_after_fixes_10": proj_10,
            "calibrated_decision": str(cal_review.get("decision") or ""),
            "ai_misread_risk": "low" if not triaged_objs else "medium",
            "human_prose_health": cal_review.get("human_prose_health") or "crisp",
            "calibration_rationale": str(cal_review.get("why_this_score") or cal_review.get("one_line_summary") or ""),
            "undersold_claims": cal_review.get("undersold_claims") or [],
            "descar_directives": cal_review.get("descar_directives") or [],
            "triaged_objections": triaged_objs,
        },
        reviews=[cal_review],
        deduped_objections=deduped,
        venue=venue,
        tier_key=tier_key,
        prior_round_count=prior_round_count,
        source=source,
        manuscript=manuscript,
    )
    if s6 is not None:
        out["score_6"] = int(round(s6)) if abs(s6 - round(s6)) < 1e-6 else round(s6, 2)
    out["why_this_score"] = str(cal_review.get("why_this_score") or "").strip()
    out["plain_essence"] = str(cal_review.get("plain_essence") or "").strip()
    out["de_packaged_audit"] = (
        cal_review.get("de_packaged_audit") if isinstance(cal_review.get("de_packaged_audit"), dict) else {}
    )
    out["top_focus_edit"] = str(cal_review.get("top_focus_edit") or "").strip()
    out["one_lever_for_plus_one"] = str(cal_review.get("one_lever_for_plus_one") or "").strip()
    return out


def _build_cross_family_comparison(
    primary_triage: dict,
    cross_review: dict,
    cross_triage: dict | None,
    *,
    primary_model: str,
    cross_model: str,
    l1: str,
    l2: str,
    lineage_independent: bool,
    lineage_warning: str | None,
) -> dict:
    """Compare primary vs secondary family votes, isolate consensus vs single-family blockers, and cap merged actions."""
    p_s6 = primary_triage.get("score_6")
    p_s10 = _parse_score(primary_triage.get("calibrated_score_10"))
    p_dec = str(primary_triage.get("calibrated_decision") or "")

    cross_ok = bool(cross_review.get("ok")) and isinstance(cross_triage, dict)
    c_s6 = cross_triage.get("score_6") if cross_ok and cross_triage else None
    c_s10 = _parse_score(cross_triage.get("calibrated_score_10")) if cross_ok and cross_triage else None
    c_dec = str((cross_triage or {}).get("calibrated_decision") or cross_review.get("decision") or "") if cross_ok else "ERROR"

    delta_s6 = round(float(c_s6) - float(p_s6), 2) if (p_s6 is not None and c_s6 is not None) else None
    delta_s10 = round(float(c_s10) - float(p_s10), 2) if (p_s10 is not None and c_s10 is not None) else None

    p_approved = [dict(x) for x in (primary_triage.get("approved_actions") or [])]
    c_approved = [dict(x) for x in ((cross_triage.get("approved_actions") or []) if cross_triage else [])]

    p_toks = [_token_set(f"{x.get('issue', '')} {x.get('location', '')}") for x in p_approved]
    c_toks = [_token_set(f"{x.get('issue', '')} {x.get('location', '')}") for x in c_approved]

    cand_pairs: list[tuple[float, int, int]] = []
    for pi, tp in enumerate(p_toks):
        for ci, tc in enumerate(c_toks):
            union = tp | tc
            sim = (len(tp & tc) / len(union)) if union else 0.0
            same_restore = (
                p_approved[pi].get("bucket") == "RESTORE_STRENGTH"
                and c_approved[ci].get("bucket") == "RESTORE_STRENGTH"
            )
            if sim >= 0.28 or (same_restore and sim >= 0.20):
                cand_pairs.append((sim, pi, ci))
    cand_pairs.sort(key=lambda t: (-t[0], t[1], t[2]))

    matched_p: set[int] = set()
    matched_c: set[int] = set()
    consensus_blockers: list[dict] = []
    bucket_rank = {"REAL_DEFECT": 0, "RESTORE_STRENGTH": 1, "CLARITY_SHIELD": 2}
    sev_rank = {"fatal": 0, "major": 1, "minor": 2}

    for sim, pi, ci in cand_pairs:
        if pi in matched_p or ci in matched_c:
            continue
        matched_p.add(pi)
        matched_c.add(ci)
        pa, ca = p_approved[pi], c_approved[ci]
        p_key = (bucket_rank.get(pa.get("bucket", ""), 2), sev_rank.get(pa.get("severity", "major"), 1))
        c_key = (bucket_rank.get(ca.get("bucket", ""), 2), sev_rank.get(ca.get("severity", "major"), 1))
        chosen = dict(ca if c_key < p_key else pa)
        chosen["families"] = ["primary", "cross_family"]
        chosen["consensus"] = True
        chosen["similarity"] = round(sim, 2)
        chosen["secondary_issue"] = ca.get("issue", "")
        consensus_blockers.append(chosen)

    primary_only = [
        dict(pa, families=["primary"], consensus=False)
        for pi, pa in enumerate(p_approved)
        if pi not in matched_p
    ]
    cross_only = [
        dict(ca, families=["cross_family"], consensus=False)
        for ci, ca in enumerate(c_approved)
        if ci not in matched_c
    ]

    all_cands = [*consensus_blockers, *primary_only, *cross_only]
    merged_real = [x for x in all_cands if x.get("bucket") == "REAL_DEFECT"]
    merged_prose = [x for x in all_cands if x.get("bucket") != "REAL_DEFECT"]
    merged_real.sort(key=lambda x: (0 if x.get("consensus") else 1, sev_rank.get(x.get("severity", "major"), 1)))
    merged_prose.sort(key=lambda x: (
        0 if x.get("consensus") else 1,
        bucket_rank.get(x.get("bucket", ""), 2),
        sev_rank.get(x.get("severity", "major"), 1),
        0 if "primary" in (x.get("families") or []) else 1,
    ))
    prose_slots = max(0, MAX_APPROVED_ACTIONS - len(merged_real))
    merged_approved = [*merged_real, *merged_prose[:prose_slots]]
    quarantined_cross = [dict(q) for q in ((cross_triage.get("quarantined_nitpicks") or []) if cross_triage else [])]

    return {
        "enabled": True,
        "ok": cross_ok,
        "primary_model": primary_model,
        "cross_model": cross_model,
        "lineages": {"primary": l1, "cross_family": l2},
        "lineage_independent": lineage_independent,
        "warning": lineage_warning,
        "report_file": cross_review.get("report_file"),
        "primary": {
            "model": primary_model,
            "lineage": l1,
            "score_6": p_s6,
            "score_10": p_s10,
            "decision": p_dec,
            "verdict": primary_triage.get("verdict"),
            "value_alignment": primary_triage.get("value_alignment"),
        },
        "cross_family": {
            "model": cross_model,
            "lineage": l2,
            "ok": cross_ok,
            "score_6": c_s6,
            "score_10": c_s10,
            "decision": c_dec,
            "verdict": cross_triage.get("verdict") if cross_triage else None,
            "value_alignment": cross_triage.get("value_alignment") if cross_triage else None,
            "plain_essence": str(cross_review.get("plain_essence") or "").strip(),
            "one_line_summary": str(cross_review.get("one_line_summary") or "").strip(),
            "top_focus_edit": str(cross_review.get("top_focus_edit") or "").strip(),
            "one_lever_for_plus_one": str(cross_review.get("one_lever_for_plus_one") or "").strip(),
            "error": cross_review.get("error") if not cross_ok else None,
        },
        "score_delta": {
            "score_6": delta_s6,
            "score_10": delta_s10,
        },
        "consensus_blockers": consensus_blockers,
        "primary_only_blockers": primary_only,
        "cross_family_only_blockers": cross_only,
        "merged_approved_actions": merged_approved,
        "quarantined_nitpicks": quarantined_cross,
        "counts": {
            "consensus": len(consensus_blockers),
            "primary_only": len(primary_only),
            "cross_family_only": len(cross_only),
            "merged_approved": len(merged_approved),
            "cross_quarantined_nitpicks": cross_triage["counts"]["quarantined_nitpicks"] if cross_triage else 0,
            "cross_vetoed_undershrink": cross_triage["counts"]["vetoed_undershrink"] if cross_triage else 0,
        },
    }


def _render_cross_family_md(cf: dict) -> list[str]:
    lins = cf.get("lineages") or {}
    p_info = cf.get("primary") or {}
    c_info = cf.get("cross_family") or {}
    deltas = cf.get("score_delta") or {}
    p_s6 = f"{p_info['score_6']}/6" if p_info.get("score_6") is not None else "—"
    c_s6 = f"{c_info['score_6']}/6" if c_info.get("score_6") is not None else "—"
    p_s10 = f"{p_info['score_10']}/10" if p_info.get("score_10") is not None else "—"
    c_s10 = f"{c_info['score_10']}/10" if c_info.get("score_10") is not None else "—"
    d6 = f"{deltas['score_6']:+g}" if deltas.get("score_6") is not None else "—"
    d10 = f"{deltas['score_10']:+g}" if deltas.get("score_10") is not None else "—"

    sec = [
        "",
        "## Cross-Family Calibration (Primary vs. Secondary Family)",
        "",
        f"- **Lineage Pair**: `{lins.get('primary') or 'unknown'}` (`{cf.get('primary_model', '?')}`) vs. "
        f"`{lins.get('cross_family') or 'unknown'}` (`{cf.get('cross_model', '?')}`) · "
        f"**Lineage Independent**: `{cf.get('lineage_independent', False)}`",
        f"- **Score Delta (`cross_family - primary`)**: `score_6: {d6}` · `score_10: {d10}`",
    ]
    if cf.get("warning"):
        sec.append(f"- **Lineage Warning**: **{cf['warning']}**")
    if not cf.get("ok"):
        sec.append(f"- **Secondary Review Error**: `{c_info.get('error') or 'failed'}`")
    sec.extend([
        "",
        "| Family Slot | Model | Lineage | 6-Pt Score | 10-Pt Score | Decision |",
        "|---|---|---|---:|---:|---|",
        f"| Primary | `{cf.get('primary_model', '?')}` | `{lins.get('primary') or 'unknown'}` | {p_s6} | {p_s10} | {p_info.get('decision') or '—'} |",
        f"| Secondary (`cross_family`) | `{cf.get('cross_model', '?')}` | `{lins.get('cross_family') or 'unknown'}` | {c_s6} | {c_s10} | {c_info.get('decision') or '—'} |",
        "",
    ])
    consensus = cf.get("consensus_blockers") or []
    p_only = cf.get("primary_only_blockers") or []
    c_only = cf.get("cross_family_only_blockers") or []
    merged = cf.get("merged_approved_actions") or []
    sec.append(f"- **Shared / Consensus Macro Blockers (`{len(consensus)}`)**:")
    if not consensus:
        sec.append("  - None (no overlapping macro blockers across families).")
    else:
        for item in consensus:
            sec.append(f"  - `[{item.get('bucket')} · {str(item.get('severity', 'major')).upper()}]` {item.get('issue', '')}")
    sec.append(
        f"- **Single-Family-Only Items (`primary={len(p_only)}`, `cross_family={len(c_only)}`)**:"
    )
    if not p_only and not c_only:
        sec.append("  - None.")
    else:
        for item in p_only:
            sec.append(f"  - *Primary-only* (`{item.get('bucket')}`): {item.get('issue', '')}")
        for item in c_only:
            sec.append(f"  - *Secondary-only* (`{item.get('bucket')}`): {item.get('issue', '')}")
    sec.append(f"- **Merged Approved Actions (`{len(merged)} <= {MAX_APPROVED_ACTIONS}`)**:")
    if not merged:
        sec.append("  - None — zero approved blockers across both families.")
    else:
        for idx, item in enumerate(merged, 1):
            fams = "+".join(item.get("families") or ["primary"])
            home = item.get("canonical_home") or item.get("location") or "Target section"
            sec.append(
                f"  {idx}. **[{item.get('bucket')} · {str(item.get('severity', 'major')).upper()} · {fams}]** "
                f"{item.get('issue', '')} → *{home}*: {item.get('surgical_action_or_reason', '—')}"
            )
    q_cross = cf.get("quarantined_nitpicks") or []
    if q_cross:
        sec.append(f"- **Secondary Quarantined / Vetoed Prescriptions (`{len(q_cross)}`)**:")
        for q in q_cross[:6]:
            sec.append(
                f"  - ~~`{q.get('id', '?')}` (`cross_family`, {q.get('severity', '?')})~~: "
                f"{q.get('issue', '')[:140]} → *{q.get('surgical_action_or_reason', 'quarantined')}*"
            )
    return sec


def render_summary_md(summary: dict) -> str:
    lines = [
        f"# Review Panel ({summary['venue']})",
        "",
        f"- Target: `{summary['target']}` (`sha256:{summary['manuscript_sha']}`, {len(summary['files'])} files)",
        f"- Model: `{summary['model']}` · Calibrator: `{summary.get('calibrator_model', 'deterministic')}` · Generated: `{summary['created_at']}`",
    ]
    ac = summary.get("ac_triage")
    if isinstance(ac, dict):
        counts = ac.get("counts") or {}
        score_head = (
            f"**`{ac['score_6']}/6` ({ac.get('calibrated_decision', '?')})** *(10-pt equiv: `{ac.get('calibrated_score_10', '?')}/10`)*"
            if ac.get("score_6") is not None
            else f"**`{ac.get('calibrated_score_10', '?')}/10` ({ac.get('calibrated_decision', '?')})**"
        )
        lines.extend([
            "",
            "## AC Calibration & Convergence Gate (Read This First — Ignore Raw Persona Noise)",
            "",
            f"- **Revision Gate**: **`{ac.get('verdict', 'SURGICAL_FIX_ONLY')}`** — {ac.get('gate_reason', '')}",
            f"- **Venue-Calibrated Score**: {score_head} "
            f"→ projected after surgical fixes: **`{ac.get('projected_score_after_fixes_10', '?')}/10`** "
            f"*(raw personas: `{ac.get('raw_scores', {})}`)*",
            f"- **Value Alignment**: `{ac.get('value_alignment', 'matched')}` · **AI Misread Risk**: `{ac.get('ai_misread_risk', '?')}` "
            f"· **Human Prose Health**: `{ac.get('human_prose_health', '?')}` · **Filter**: `{counts.get('approved_total', 0)}` approved "
            f"(`{counts.get('restore_strength', 0)}` restore-strength + `{counts.get('real_defects', 0)}` real defects + "
            f"`{counts.get('clarity_shields', 0)}` clarity shields) / "
            f"`{counts.get('quarantined_nitpicks', 0)}` quarantined (`{counts.get('vetoed_undershrink', 0)}` undershrink-vetoed) / "
            f"`{counts.get('dismissed', 0)}` dismissed",
            f"- **Calibration Note**: {ac.get('calibration_rationale', '')}",
        ])
        for ds in (ac.get("descar_directives") or []):
            lines.append(f"- **De-Scar Directive (Delete, Do Not Add)**: {ds}")
        depack = ac.get("de_packaged_audit") if isinstance(ac.get("de_packaged_audit"), dict) else {}
        if ac.get("plain_essence") or depack or ac.get("top_focus_edit") or ac.get("one_lever_for_plus_one"):
            lines.extend(["", "## De-Packaged 6-Point Venue Review", ""])
            if ac.get("plain_essence"):
                lines.append(f"- **Plain-Language Essence**: {ac['plain_essence']}")
            for tc in (depack.get("true_core_contributions") or []):
                lines.append(f"- **True Core Contribution (Keep & Foreground)**: {tc}")
            for pk in (depack.get("packaging_or_distractions") or []):
                lines.append(f"- **Packaging / Competing Clutter (Trim or Demote)**: {pk}")
            if ac.get("top_focus_edit"):
                lines.append(f"- **Top 1 Focus Edit (Highest-Leverage Subtraction)**: {ac['top_focus_edit']}")
            if ac.get("one_lever_for_plus_one"):
                lines.append(f"- **Single `+1` Score Lever**: {ac['one_lever_for_plus_one']}")
    lines.extend([
        "",
        "## Scoreboard",
        "",
        "| Persona | Score | Decision | Confidence | Summary |",
        "|---|---:|---|---:|---|",
    ])
    if isinstance(ac, dict) and ac.get("calibrated_score_10") is not None:
        lines.append(
            f"| **AC Calibrated** | **{ac['calibrated_score_10']}/10** | **{ac.get('calibrated_decision', '—')}** | "
            f"— | {str(ac.get('calibration_rationale', '')).replace('|', '/')} |"
        )
    for r in summary["reviews"]:
        if not r.get("ok"):
            lines.append(f"| {r['persona']} | — | ERROR | — | {r.get('error', 'failed')} |")
        else:
            sc_disp = (
                f"{r['score_6']}/6 ({r.get('score_10', '—')}/10)"
                if r.get("score_6") is not None
                else f"{r.get('score_10', '—')}/10"
            )
            lines.append(
                f"| {r['persona']} | {sc_disp} | {r.get('decision', '—')} | "
                f"{r.get('confidence_5', '—')}/5 | {str(r.get('one_line_summary', '')).replace('|', '/')} |"
            )
    cf = summary.get("cross_family_comparison")
    if isinstance(cf, dict) and cf.get("enabled"):
        lines.extend(_render_cross_family_md(cf))
    ratchet = summary.get("score_ratchet")
    if isinstance(ratchet, dict):
        lines.extend(["", "## Score Ratchet (vs Prior Panel)", ""])
        status = ratchet.get("status") or ("PASS" if ratchet.get("ok") else "FAIL")
        if status == "PASS":
            lines.append(f"- PASS: no `fair`/`friendly` score drop (`{ratchet.get('current_scores')}` vs `{ratchet.get('prior_scores')}`).")
        elif status == "INCOMPLETE":
            missing_str = ", ".join(ratchet.get("missing") or ["fair"])
            lines.append(f"- **INCOMPLETE**: missing current score for `{missing_str}` (`{ratchet.get('current_scores')}` vs `{ratchet.get('prior_scores')}`); cannot confirm non-regression.")
        else:
            lines.append(f"- **REGRESSION ALERT**: {', '.join(ratchet.get('regressions') or [ratchet.get('error', 'ratchet failed')])} — revert inline caveat patches and relocate trade-offs to Experiments/Limitations.")
    balances = [
        (r["persona"], r.get("contribution_balance"))
        for r in summary["reviews"]
        if r.get("ok") and isinstance(r.get("contribution_balance"), dict)
    ]
    if balances:
        lines.extend(["", "## Contribution & Balance Audit (Overclaim vs. Over-Defense)", ""])
        for pname, cb in balances:
            lines.append(
                f"- **{pname}**: overclaim=`{cb.get('overclaim_risk', '?')}` · over-defense=`{cb.get('overdefense_risk', '?')}` — "
                f"{cb.get('motivation_impact', '')}"
            )
    if isinstance(ac, dict):
        lines.extend([
            "",
            f"## Approved Surgical Action List (AC Filtered <= {MAX_APPROVED_ACTIONS} — Touch Nothing Else)",
            "",
            "> **Anti-Oscillation & Human-Readability Rule**: Implement ONLY the items below. `CLARITY_SHIELD` edits must stay in their single canonical home (`Method`/`Setup`/`Experiments`) with **net word delta <= 0**; never copy caveats into Abstract ending, Conclusion opening, or Fig. 1 caption.",
            "",
        ])
        approved = ac.get("approved_actions") or []
        if ac.get("verdict") == "CONVERGED_STOP_REVISING":
            lines.append("- **CONVERGED — STOP REVISING**: Zero objective defects remain. Do not patch quarantined AI nitpicks or run another review loop.")
        elif not approved:
            lines.append("- No new caveats or additions approved (follow De-Scar Directives above if prose is cluttered).")
        for idx, item in enumerate(approved, 1):
            loc = f" (`{item['location']}`)" if item.get("location") else ""
            home = item.get("canonical_home") or item.get("location") or "Target section"
            reroute_tag = " **[REROUTED]**" if item.get("rerouted_from_high_salience") else ""
            delta_tag = " *(net words <= 0)*" if item.get("bucket") == "CLARITY_SHIELD" else ""
            lines.append(
                f"{idx}. **[{item['bucket']} · {str(item.get('severity', 'major')).upper()} · {item.get('persona', 'fair')}]** "
                f"{item.get('issue', '')}{loc}{reroute_tag}{delta_tag}  \n"
                f"   - Canonical home: {home}  \n"
                f"   - Surgical action: {item.get('surgical_action_or_reason', '—')}"
            )
        quarantined = ac.get("quarantined_nitpicks") or []
        if quarantined:
            lines.extend([
                "",
                "## Quarantined AI Nitpicks (FORBIDDEN — Would Harm Human Reviewer Readability)",
                "",
            ])
            for q in quarantined[:8]:
                rtag = " **[REROUTED]**" if q.get("rerouted_from_high_salience") else ""
                lines.append(
                    f"- ~~`{q.get('id', '?')}` ({q.get('persona', '?')}, {q.get('severity', '?')})~~: "
                    f"{q.get('issue', '')[:140]}{rtag} → *{q.get('surgical_action_or_reason', 'quarantined')}*"
                )
        return "\n".join(lines) + "\n"

    lines.extend([
        "",
        "## Prioritized Defense Action List (Fatal → Major → Minor)",
        "",
        "> **Writer Isolation Rule**: Do not copy raw `hostile` caveats into Abstract ending or Conclusion opening; follow each item's `Landing zone`.",
        "",
    ])
    actions = summary["prioritized_objections"]
    if not actions:
        lines.append("- No objections parsed.")
    else:
        for idx, item in enumerate(actions, 1):
            loc = f" (`{item['location']}`)" if item.get("location") else ""
            lz = item.get("landing_zone") or item.get("location") or "Target section"
            reroute_tag = " **[REROUTED]**" if item.get("rerouted_from_high_salience") else ""
            lines.append(
                f"{idx}. **[{str(item.get('severity', 'major')).upper()} · {item['persona']}]** "
                f"{item.get('issue', '')}{loc}{reroute_tag}  \n"
                f"   - Landing zone: {lz}  \n"
                f"   - Defense / experiment: {item.get('defense_or_exp', '—')}"
            )
    return "\n".join(lines) + "\n"


def run_panel(args: argparse.Namespace, *, runner=subprocess.run) -> int:
    boost = rds_profile.active_gpt_boost()
    default_personas = "friendly,fair,hostile" if boost.get("full_review_panel") else ",".join(DEFAULT_PERSONAS)
    raw_personas = args.personas if args.personas is not None else default_personas
    effective_effort = args.effort or boost.get("effort", "high")
    personas = [p.strip().lower() for p in raw_personas.split(",") if p.strip()]
    bad = [p for p in personas if p not in PERSONAS]
    if not personas or bad:
        raise ValueError(f"invalid --personas: {bad or raw_personas} (expected subset of {list(PERSONAS)})")
    target = args.target.expanduser().resolve(strict=True)
    repo = (args.repo.expanduser().resolve(strict=True) if args.repo
            else (target.parent if target.is_file() else target))
    manuscript, files, sha = collect_manuscript(target, max_chars=args.max_chars)
    resolved_model = rds_profile.role_model(args.model, skill="paper-write")
    calibrator_model = _resolve_calibrator_model(getattr(args, "calibrator_model", "review-calibrator"))
    no_calibrate = bool(getattr(args, "no_calibrate", False))
    triage_only = bool(getattr(args, "triage_only", False))
    cross_family_flag = bool(getattr(args, "cross_family", False))
    raw_cross_model = getattr(args, "cross_model", "cross-family-reviewer") or "cross-family-reviewer"
    cross_model = _resolve_cross_family_model(raw_cross_model)
    out_dir = args.out_dir.expanduser().resolve()
    cross_rf = out_dir / "review_cross_family.json"
    cross_family_active = cross_family_flag if not triage_only else bool(cross_family_flag or cross_rf.is_file())
    l1, l2, lineage_independent, lineage_warning = (
        _check_cross_family_lineage(resolved_model, cross_model) if cross_family_active else ("", "", False, None)
    )
    no_ratchet = bool(getattr(args, "no_ratchet", False))
    raw_prior = getattr(args, "prior_panel", None)
    prior_path: Path | None = None
    prior_data: dict | None = None
    if not no_ratchet:
        if raw_prior is not None:
            prior_path = raw_prior.expanduser().resolve()
            prior_data = _validate_prior_panel(prior_path)
        else:
            prior_path = _discover_prior_panel(out_dir, target=target, venue=args.venue, model=resolved_model)
            if prior_path is not None:
                prior_data = _validate_prior_panel(prior_path)
    story_spine = _discover_story_spine(target, repo)
    prompts = {
        p: build_prompt(p, manuscript, venue=args.venue, sha=sha, focus=args.focus, story_spine=story_spine)
        for p in personas
    }
    cross_prompt = (
        prompts.get("calibrated")
        or build_prompt("calibrated", manuscript, venue=args.venue, sha=sha, focus=args.focus, story_spine=story_spine)
    ) if cross_family_active else ""
    single_pass_plan = personas == ["calibrated"]
    if args.dry_run:
        if cross_family_active and lineage_warning:
            print(lineage_warning, file=sys.stderr)
        dry_payload = {
            "target": str(target), "repo": str(repo), "files": files, "manuscript_sha": sha,
            "model": resolved_model,
            "calibrator_model": None if (no_calibrate or single_pass_plan) else calibrator_model,
            "cross_family": cross_family_active,
            "cross_model": cross_model if cross_family_active else None,
            "lineages": {"primary": l1, "cross_family": l2} if cross_family_active else None,
            "lineage_independent": lineage_independent if cross_family_active else None,
            "lineage_warning": lineage_warning if cross_family_active else None,
            "llm_calls_planned": (
                (0 if triage_only else len(personas) + (1 if cross_family_active else 0))
                + (0 if (no_calibrate or single_pass_plan) else 1)
            ),
            "venue": args.venue, "personas": personas, "effort": effective_effort,
            "triage_only": triage_only,
            "out_dir": str(out_dir), "prior_panel": str(prior_path) if prior_path else None,
            "prompt_chars": {
                **{k: len(v) for k, v in prompts.items()},
                **({"cross_family": len(cross_prompt)} if cross_family_active else {}),
            },
        }
        print(json.dumps(dry_payload, ensure_ascii=False, indent=2))
        return 0
    if cross_family_active and lineage_warning and not triage_only:
        print(lineage_warning, file=sys.stderr)
    out_dir.mkdir(parents=True, exist_ok=True)
    cross_review: dict | None = None
    if triage_only:
        existing_summary_sha = ""
        existing_summary_file = out_dir / "panel_summary.json"
        if existing_summary_file.is_file():
            try:
                existing_summary_sha = str(
                    json.loads(existing_summary_file.read_text(encoding="utf-8-sig")).get("manuscript_sha") or ""
                ).strip()
            except (OSError, ValueError):
                existing_summary_sha = ""
        if existing_summary_sha and existing_summary_sha != sha:
            raise ValueError(
                f"--triage-only refused stale panel in {out_dir} (recorded manuscript_sha={existing_summary_sha} != current {sha}); "
                "re-run without --triage-only after editing the manuscript"
            )
        reviews = []
        for p in ("calibrated", "friendly", "fair", "hostile"):
            rf = out_dir / f"review_{p}.json"
            if not rf.is_file():
                continue
            parsed = extract_json_payload(rf.read_text(encoding="utf-8-sig", errors="replace"))
            if isinstance(parsed, dict):
                rec_sha = str(parsed.get("manuscript_sha") or "").strip()
                if rec_sha and rec_sha != sha:
                    raise ValueError(
                        f"--triage-only refused stale {rf.name} (recorded manuscript_sha={rec_sha} != current {sha}); "
                        "re-run without --triage-only after editing the manuscript"
                    )
            norm = _normalize_parsed_review(parsed, p) if isinstance(parsed, dict) else None
            if norm is not None:
                norm["manuscript_sha"] = sha
                norm["ok"] = True
                norm["report_file"] = str(rf)
                reviews.append(norm)
        if not reviews:
            raise ValueError(f"--triage-only found no valid review_<persona>.json files in {out_dir}")
        if cross_family_active:
            if not cross_rf.is_file():
                raise ValueError(f"--triage-only --cross-family found no review_cross_family.json in {out_dir}")
            parsed_cf = extract_json_payload(cross_rf.read_text(encoding="utf-8-sig", errors="replace"))
            if isinstance(parsed_cf, dict):
                rec_cf_sha = str(parsed_cf.get("manuscript_sha") or "").strip()
                if rec_cf_sha and rec_cf_sha != sha:
                    raise ValueError(
                        f"--triage-only refused stale {cross_rf.name} (recorded manuscript_sha={rec_cf_sha} != current {sha}); "
                        "re-run without --triage-only after editing the manuscript"
                    )
            norm_cf = _normalize_parsed_review(parsed_cf, "calibrated") if isinstance(parsed_cf, dict) else None
            if norm_cf is None:
                raise ValueError(f"--triage-only found invalid JSON in {cross_rf}")
            if raw_cross_model == "cross-family-reviewer" and isinstance(parsed_cf, dict) and parsed_cf.get("model_used"):
                cross_model = str(parsed_cf["model_used"]).strip() or cross_model
            l1, l2, lineage_independent, lineage_warning = _check_cross_family_lineage(resolved_model, cross_model)
            if lineage_warning:
                print(lineage_warning, file=sys.stderr)
            norm_cf["manuscript_sha"] = sha
            norm_cf["family_slot"] = "cross_family"
            norm_cf["model_used"] = cross_model
            norm_cf["ok"] = True
            norm_cf["report_file"] = str(cross_rf)
            cross_review = norm_cf
    else:
        for p, txt in prompts.items():
            (out_dir / f"prompt_{p}.md").write_text(txt, encoding="utf-8")
        if cross_family_active:
            (out_dir / "prompt_cross_family.md").write_text(cross_prompt, encoding="utf-8")
        total_jobs = len(personas) + (1 if cross_family_active else 0)
        with ThreadPoolExecutor(max_workers=min(4, total_jobs)) as pool:
            futs = [
                pool.submit(
                    _run_persona, p, prompts[p], repo=repo, model=resolved_model, effort=effective_effort,
                    out_file=out_dir / f"review_{p}.json", timeout=args.timeout, runner=runner,
                    manuscript_sha=sha, family_slot="primary",
                )
                for p in personas
            ]
            cf_fut = (
                pool.submit(
                    _run_persona, "calibrated", cross_prompt, repo=repo, model=cross_model, effort=effective_effort,
                    out_file=cross_rf, timeout=args.timeout, runner=runner,
                    manuscript_sha=sha, family_slot="cross_family",
                )
                if cross_family_active
                else None
            )
            reviews = [f.result() for f in futs]
            if cf_fut is not None:
                cross_review = cf_fut.result()

    sev_rank = {"fatal": 0, "major": 1, "minor": 2}
    persona_rank = {"calibrated": 0, "cross_family": 0, "fair": 0, "hostile": 1, "friendly": 2}
    objections = []
    for r in reviews:
        if not r.get("ok"):
            continue
        for ob in r.get("objections") or []:
            if isinstance(ob, dict):
                objections.append(_apply_landing_zone_isolation(dict(ob, persona=r["persona"])))
    objections.sort(key=lambda o: (
        sev_rank.get(str(o.get("severity", "major")).lower(), 1),
        persona_rank.get(str(o.get("persona", "fair")), 1),
    ))
    prior_rounds = _count_prior_rounds(out_dir, target=target, venue=args.venue, model=resolved_model)
    single_calibrated_ok = len(reviews) == 1 and reviews[0].get("persona") == "calibrated" and bool(reviews[0].get("ok"))
    if single_calibrated_ok:
        ac_triage = _triage_from_single_calibrated_review(
            reviews[0],
            objections,
            venue=args.venue,
            manuscript=manuscript,
            prior_round_count=prior_rounds,
        )
    elif no_calibrate:
        ac_triage = deterministic_triage_and_calibrate(
            reviews, objections, venue=args.venue, manuscript=manuscript,
            prior_round_count=prior_rounds, source="deterministic_only",
        )
    else:
        ac_triage = _run_ac_calibrator(
            manuscript,
            reviews,
            objections,
            repo=repo,
            out_dir=out_dir,
            venue=args.venue,
            sha=sha,
            calibrator_model=calibrator_model,
            effort=effective_effort,
            timeout=args.timeout,
            runner=runner,
            prior_round_count=prior_rounds,
            story_spine=story_spine,
        )
    (out_dir / "ac_triage.json").write_text(json.dumps(ac_triage, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    cross_family_comparison: dict | None = None
    if cross_family_active and cross_review is not None:
        cross_objections: list[dict] = []
        if cross_review.get("ok"):
            for ob in cross_review.get("objections") or []:
                if isinstance(ob, dict):
                    cross_objections.append(_apply_landing_zone_isolation(dict(ob, persona="cross_family")))
            cross_objections.sort(key=lambda o: sev_rank.get(str(o.get("severity", "major")).lower(), 1))
            cross_triage = _triage_from_single_calibrated_review(
                cross_review,
                cross_objections,
                venue=args.venue,
                manuscript=manuscript,
                prior_round_count=prior_rounds,
                persona_label="cross_family",
                source="cross_family_calibrated",
            )
        else:
            cross_triage = None
        cross_family_comparison = _build_cross_family_comparison(
            ac_triage,
            cross_review,
            cross_triage,
            primary_model=resolved_model,
            cross_model=cross_model,
            l1=l1,
            l2=l2,
            lineage_independent=lineage_independent,
            lineage_warning=lineage_warning,
        )

    summary = {
        "target": str(target),
        "files": files,
        "manuscript_sha": sha,
        "venue": args.venue,
        "model": resolved_model,
        "calibrator_model": None if (no_calibrate or single_calibrated_ok) else calibrator_model,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reviews": reviews,
        "ac_triage": ac_triage,
        "cross_family_comparison": cross_family_comparison,
        "score_ratchet": None,
        "prioritized_objections": objections,
    }
    summary_json = out_dir / "panel_summary.json"
    summary_md = out_dir / "panel_summary.md"
    # Always persist paid LLM review outputs before running score ratchet evaluation.
    summary_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary_md.write_text(render_summary_md(summary), encoding="utf-8")

    ratchet: dict | None = None
    if prior_path is not None:
        try:
            ratchet = _evaluate_score_ratchet(reviews, prior_path, prior_data=prior_data)
            # Also track calibrated AC score & prose-health regression when both panels carry ac_triage.
            if isinstance(ratchet, dict) and isinstance(prior_data, dict):
                prior_ac = prior_data.get("ac_triage")
                if (
                    isinstance(prior_ac, dict)
                    and ac_triage.get("source") in ("llm_ac_calibrator", "single_pass_calibrated")
                    and prior_ac.get("source") in ("llm_ac_calibrator", "single_pass_calibrated")
                ):
                    p_cal = _parse_score(prior_ac.get("calibrated_score_10"))
                    c_cal = _parse_score(ac_triage.get("calibrated_score_10"))
                    if p_cal is not None and c_cal is not None:
                        ratchet["prior_calibrated_score_10"] = p_cal
                        ratchet["current_calibrated_score_10"] = c_cal
                        if c_cal + 0.25 < p_cal:
                            ratchet["regressions"].append(f"ac_calibrated: {p_cal:g}/10 -> {c_cal:g}/10")
                            ratchet["status"] = "FAIL"
                            ratchet["ok"] = False
        except Exception as exc:
            ratchet = {
                "prior_file": str(prior_path),
                "prior_scores": {},
                "current_scores": {},
                "regressions": [],
                "missing": [],
                "status": "ERROR",
                "error": str(exc),
                "ok": False,
            }
        summary["score_ratchet"] = ratchet
        summary_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        summary_md.write_text(render_summary_md(summary), encoding="utf-8")
    ok_all = all(r.get("ok") for r in reviews) and (cross_review is None or bool(cross_review.get("ok")))
    s6_tag = f"score_6={ac_triage['score_6']}/6 " if ac_triage.get("score_6") is not None else ""
    print(
        f"PANEL {'OK' if ok_all else 'PARTIAL'} sha={sha} gate={ac_triage['verdict']} "
        f"{s6_tag}calibrated={ac_triage['calibrated_score_10']}/10 ({ac_triage['calibrated_decision']}) summary={summary_md}"
    )
    print(
        f"  AC_FILTER  approved={ac_triage['counts']['approved_total']} "
        f"(real={ac_triage['counts']['real_defects']}, shield={ac_triage['counts']['clarity_shields']})  "
        f"quarantined={ac_triage['counts']['quarantined_nitpicks']}  prose={ac_triage['human_prose_health']}"
    )
    for r in reviews:
        if r.get("ok"):
            print(f"  {r['persona']:8s}  {r.get('score_10', '?')}/10  {r.get('decision', '?')}")
        else:
            print(f"  {r['persona']:8s}  ERROR: {r.get('error', '?')}")
    if cross_review is not None:
        if cross_review.get("ok"):
            print(f"  cross     {cross_review.get('score_10', '?')}/10  {cross_review.get('decision', '?')}  ({cross_model})")
        else:
            print(f"  cross     ERROR: {cross_review.get('error', '?')}  ({cross_model})")
    strict_ratchet = bool(getattr(args, "strict_ratchet", False)) and not getattr(args, "allow_regression", False)
    if ratchet and ratchet.get("regressions"):
        msg = "SCORE RATCHET NOTE: " + ", ".join(ratchet["regressions"])
        if strict_ratchet:
            print(msg.replace("NOTE:", "FAILED:"), file=sys.stderr)
            return 2
        print(f"  {msg} (advisory; pass --strict-ratchet to enforce)")
    if ratchet and ratchet.get("status") in ("INCOMPLETE", "ERROR") and strict_ratchet:
        detail = ", ".join(ratchet.get("missing") or []) or str(ratchet.get("error") or ratchet.get("status"))
        print(f"SCORE RATCHET {ratchet['status']}: {detail}", file=sys.stderr)
        return 1
    return 0 if ok_all else 1


def main(argv: list[str] | None = None, *, runner=subprocess.run) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("target", type=Path, help="Compiled manuscript .pdf, LaTeX paper directory, or .tex/.md file")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--repo", type=Path, default=None, help="working repository passed to read-only reviewer")
    ap.add_argument(
        "--personas",
        default=None,
        help="comma-separated subset of calibrated,friendly,fair,hostile (default: calibrated — 1 LLM call total)",
    )
    ap.add_argument("--venue", default="ICML", help="target venue name (e.g. ICML, NeurIPS, ICLR, ICME)")
    ap.add_argument("--model", default="independent-reviewer")
    ap.add_argument("--cross-family", action="store_true",
                    help="opt-in dual-family blind review running 1 calibrated pass on a secondary vendor lineage")
    ap.add_argument("--cross-model", default="cross-family-reviewer",
                    help="secondary reviewer role/model used when --cross-family is enabled")
    ap.add_argument("--calibrator-model", default="review-calibrator",
                    help="Stage-2 AC filter & score-calibration model role (defaults to review-calibrator -> editorial-reviewer)")
    ap.add_argument("--no-calibrate", action="store_true",
                    help="skip Stage-2 LLM AC calibrator and use 0-token deterministic triage")
    ap.add_argument("--triage-only", action="store_true",
                    help="re-run Stage-2 AC triage & score calibration on existing review_*.json in --out-dir")
    ap.add_argument("--effort", default=None)
    ap.add_argument("--focus", default="", help="optional specific question to check alongside full review")
    ap.add_argument("--prior-panel", type=Path, default=None, help="prior panel_summary.json for score-ratchet regression check (auto-discovered if omitted)")
    ap.add_argument("--no-ratchet", action="store_true", help="skip automatic score-ratchet comparison against prior panels")
    ap.add_argument("--strict-ratchet", action="store_true", help="return exit code 2 on score drops (default is advisory-only)")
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
