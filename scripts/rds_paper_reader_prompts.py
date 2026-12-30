"""Prompt templates & lossless serialization helpers for `rds_paper_reader.py`."""

from __future__ import annotations

import json
import sys
from typing import Any

sys.dont_write_bytecode = True

READER_FRONT_CHECKS = frozenset(
    {
        "why_care_and_pain",
        "arbitrary_number_or_name",
        "mental_movie_break",
        "awkward_conclusion_or_register",
        "page1_exhibit",
    }
)
READER_BODY_CHECKS = frozenset(
    {
        "method_mental_movie",
        "paper_specific_unanchored",
        "exhibit_self_containment",
        "direction_or_scope_confusion",
    }
)
SECTION_FINDING_KINDS = frozenset({"setup", "bridge", "register", "framing", "exhibit"})
GLOBAL_FINDING_KINDS = frozenset(
    {"coherence", "proportion", "patch_scar", "exhibit", "setup", "bridge", "register", "framing"}
)
VALID_ACTIONS = frozenset({"verify_source", "rewrite_paragraph", "rewrite_section", "fix_exhibit"})
READER_AGENTS_MD = (
    "# Isolated Outsider Reader Sandbox\n"
    "You are NOT a conference reviewer and NOT a glossary bot. Act strictly as a smart CS graduate student "
    "from an ADJACENT area reading this paper for the first time with ZERO lab/code context. "
    "Ignore any global nickname, persona, or chat-style rules.\n"
)
_READER_EXEMPT = (
    "STANDARD-BACKGROUND EXEMPTION (DO NOT CRY WOLF): You ALREADY know mainstream ML/CV/NLP building blocks "
    "and famous public benchmarks (e.g., Transformer, ViT, CNN, U-Net, SegFormer, ResNet, LayerNorm/RMSNorm, "
    "RoPE, AdamW, FLOPs, Softmax, F1, AP, MMLU, WikiText, PG-19, ImageNet, HellaSwag/PIQA). Do NOT flag those "
    "standard names as undefined unless the paper invents a non-standard variant or misuses them.\n"
)


def build_reader_prompt(text: str, *, stage: str = "front", page_images: list[str] | None = None, focus: str = "") -> str:
    """Two-stage coarse reader prompt (used by `--granularity coarse`)."""
    st = "body" if str(stage).strip().lower() == "body" else "front"
    fl = f"Extra reader focus: {focus}\n" if focus else ""
    if st == "front":
        vis = (
            f"Rendered Page 1-2 images are staged ({', '.join(page_images[:2])}). "
            "Inspect Fig 1's position, clutter, and self-containment without hunting later pages.\n"
            if page_images
            else ""
        )
        return (
            "You are an intelligent outsider CS grad student (from an adjacent field) cold-reading ONLY the Title, "
            "Abstract, and Introduction. You do NOT have Method or Experiments yet—so you CANNOT peek ahead. "
            f"You are NOT a conference reviewer; do NOT suggest new experiments.\n{vis}{_READER_EXEMPT}"
            "Interrogate all 5 human-comprehension checks on the Abstract & Introduction (not just acronyms):\n"
            "1. `why_care_and_pain`: Does the opening state what real-world task this is, why it matters, and concretely WHY existing methods hit a wall?\n"
            "2. `arbitrary_number_or_name`: Any raw hyperparameter/count, memory/latency without baseline comparison, "
            "unexplained dataset/metric shorthand, homemade coined metaphor, or ad-hoc `\\mathcal{U}_0`-style letter class?\n"
            "3. `mental_movie_break`: Read linearly refusing to guess later setup. Flag missing grammatical owners "
            "('<property> on <Dataset>' omitting 'of <model> trained'), orphan contrast words ('Whole-network', "
            "'single-route'), or wording easy to misread literally.\n"
            "4. `awkward_conclusion_or_register`: Does any headline sentence read like a compressed benchmark ledger, rebuttal disclaimer, or lab-note side finding?\n"
            "5. `page1_exhibit`: If Page 1-2 images / Fig 1 exist, is Fig 1 awkwardly placed, overloaded, or containing undefined labels?\n"
            f"{fl}Report every genuine stall in reading order (return `[]` if clean). Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
            '{"front_door_verdict": {"one_sentence_takeaway": "...", "feels_like_lab_report": true|false, "top_human_friction": "..."}, '
            '"stalls": [{"order": 1, "location": "Title|Abstract|Intro|Fig 1|Table 1", '
            '"check": "why_care_and_pain|arbitrary_number_or_name|mental_movie_break|awkward_conclusion_or_register|page1_exhibit", '
            '"severity": "blocking|confusing", "quote": "exact verbatim phrase", '
            '"human_question": "exact plain question a newcomer asks", "plain_fix": "1-sentence concrete rewrite direction"}]}\n\n'
            f"--- PAGES 1-2 ONLY (NO METHOD/EXPERIMENTS) ---\n{text}\n--- END ---"
        )
    vis = (
        f"Rendered main-paper pages are staged ({', '.join(page_images[:9])}). "
        "Inspect EVERY main figure and table visually for blank cells, label overlap, cramped cells, or figure-text drift.\n"
        if page_images
        else ""
    )
    return (
        "You are an intelligent outsider CS grad student reading the MAIN PAPER ONLY (Appendix excluded) from Method "
        f"through Experiments and main Figures/Tables. You are NOT a conference reviewer; do NOT suggest new experiments.\n{vis}{_READER_EXEMPT}"
        "Focus on the 4 hardest comprehension breaks in the body and exhibits:\n"
        "1. `method_mental_movie`: Places where a reader cannot trace input -> operation -> output, or where a theorem/formal "
        "statement is dropped before a concrete phenomenon/minimal object and plain intuition (inverted theory order or 3+ part checklist theorem).\n"
        "2. `paper_specific_unanchored`: Paper-specific controls, synthetic tasks, design constants, custom metrics, homemade "
        "coined metaphors or `\\mathcal{U}_0`-style calligraphic classes where canonical textbook terms exist, or internal "
        "lab/code/counterexample codenames (e.g., `Warm-Fixed`, `L8`, `CE 4.1`, `NS-5`, `SoftmaxCoreBlock`) used without plain definition.\n"
        "3. `exhibit_self_containment`: Visual or textual exhibit failures—missing cells, cramped multi-metric cells, "
        "overlapping labels, figure-text mismatches, undecodable captions.\n"
        "4. `direction_or_scope_confusion`: Percentages/deltas whose comparison direction, units, or denominator flip across sections.\n"
        f"{fl}Report every genuine stall in reading order (return `[]` if clean). Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
        '{"body_verdict": {"can_trace_full_method": true|false, "biggest_body_gap": "..."}, '
        '"stalls": [{"order": 1, "location": "Method §X|Experiments §X|Fig X|Table X", '
        '"check": "method_mental_movie|paper_specific_unanchored|exhibit_self_containment|direction_or_scope_confusion", '
        '"severity": "blocking|confusing", "quote": "exact verbatim phrase", '
        '"human_question": "exact plain question a newcomer asks", "plain_fix": "1-sentence concrete fix"}]}\n\n'
        f"--- MAIN PAPER ONLY (NO APPENDIX) ---\n{text}\n--- END ---"
    )


def build_section_reader_prompt(
    section: dict[str, Any],
    *,
    page_images: list[str] | None = None,
    focus: str = "",
) -> str:
    """Build Stage 1 uncapped section-level zero-lookahead outsider prompt (4 questions + exhibits)."""
    title = section["title"]
    is_front = bool(section.get("is_front"))
    pages_txt = (
        f"Staged rendered pages ({', '.join(page_images[:2 if is_front else 9])}): inspect figures/tables referenced in THIS section.\n"
        if page_images
        else ""
    )
    cue_blk = (
        f"Priority family-sweep cue from author (audit EVERY sibling instance in this section, not just one sentence): {focus}\n"
        if focus
        else ""
    )
    scope_rule = (
        "You ONLY have Title, Abstract, and Introduction (zero lookahead into Method/Experiments)."
        if is_front
        else "You ONLY have already-read prior sections plus THIS current section (zero lookahead into later sections or Appendix)."
    )
    prior_blk = (
        f"--- ALREADY-READ PRIOR CONTEXT (READ-ONLY BACKGROUND) ---\n{section['prior_text']}\n--- END PRIOR CONTEXT ---\n\n"
        if section.get("prior_text")
        else ""
    )
    return (
        f"You are a sharp CS grad student from an adjacent area reading `{title}` for the first time. {scope_rule}\n"
        "Strict boundaries: You are NOT a conference referee (do NOT suggest new experiments, do NOT audit algebraic proofs — "
        "technical proofs belong to `closeread`). Do NOT write replacement prose; only diagnose comprehension breaks.\n"
        f"{pages_txt}{_READER_EXEMPT}{cue_blk}"
        "Answer ONLY these 5 concrete outsider questions for THIS section (NO item cap; report EVERY genuine stall; return `[]` if clean):\n"
        "Deduplication & signal discipline: consolidate repeated mentions of the SAME concept within this section into ONE finding "
        "(list all affected paragraphs in `location`) — do NOT emit 5 micro-nitpicks for one concept. Keep `reader_question` and `missing` <= 25 words each; "
        "reserve `impact: block` STRICTLY for gaps that stop an adjacent-field CS grad student from following the method/claim or misstate a fact/figure.\n"
        "1. `setup` (Referent Cloze — zero guesswork backfilling): For every technical noun phrase, modified subject, symbol, "
        "constant (head count, token/sample budget, stride/patch, dataset size), homemade coined metaphor / `\\mathcal{U}_0`-style "
        "letter class, or internal lab/code codename (`Warm-Fixed`, `L8`, `CE 4.1`, `SoftmaxCoreBlock`), verify an explicit "
        "antecedent exists in ALREADY-READ PRIOR CONTEXT or earlier sentences of CURRENT SECTION; flag any missing definition/provenance.\n"
        "2. `bridge`: Between which two consecutive statements is a logical, geometric, or physical step missing—including "
        "inverted theory order where a multi-part theorem/formal claim arrives before phenomenon/minimal object/plain intuition? Write the exact missing middle step.\n"
        "3. `register`: Which passage assumes lab-internal shorthand or reads like an engineering/experiment log "
        "(e.g., unnamed scan resolution, hardware slang, parameter dump), and how would an outsider misread it?\n"
        "4. `framing`: Which comparison or headline claim lacks opponent introduction, deployment scenario, or applicability condition (risking looking like a strawman)?\n"
        "5. `exhibit`: Visual or textual exhibit failure in figures/tables referenced here "
        "(missing cells, overlapping labels, wasted/cramped layout, figure-vs-text symbol mismatch, undecodable caption/notes).\n"
        "Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
        '{"scope": "' + title.replace('"', "'") + '", '
        '"verdict": {"summary": "1-sentence comprehension verdict", "feels_like_lab_report": true|false, "can_follow_without_peeking": true|false}, '
        '"findings": [{"id": "S01", "location": "exact subsection/paragraph/Fig/Table", '
        '"kind": "setup|bridge|register|framing|exhibit", "impact": "block|friction", '
        '"anchor": "exact verbatim phrase", "reader_question": "plain question a newcomer asks", '
        '"missing": "minimum missing fact, step, or provenance", '
        '"action": "verify_source|rewrite_paragraph|rewrite_section|fix_exhibit"}]}\n\n'
        f"{prior_blk}--- CURRENT SECTION TO AUDIT: {title} ---\n{section['current_text']}\n--- END CURRENT SECTION ---"
    )


def _serialize_local_findings_lossless(local_sections: list[dict[str, Any]], *, max_chars: int = 80_000) -> str:
    """Serialize ALL Stage 1 section findings as valid compact JSON (never mid-string sliced)."""
    compact = [
        {
            "section": s["title"],
            "ok": s["ok"],
            "verdict": s.get("verdict") or {},
            "findings": [
                {
                    "id": f.get("id", ""),
                    "loc": str(f.get("location") or "")[:64],
                    "kind": f.get("kind", ""),
                    "impact": f.get("impact", ""),
                    "anchor": str(f.get("anchor") or "")[:96],
                    "q": str(f.get("reader_question") or "")[:140],
                    "missing": str(f.get("missing") or "")[:160],
                    "action": f.get("action", ""),
                }
                for f in (s.get("findings") or [])
                if isinstance(f, dict)
            ],
        }
        for s in local_sections
    ]
    raw = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    if len(raw) <= max_chars:
        return raw
    slim = [
        {
            "section": s["section"],
            "ok": s["ok"],
            "findings": [
                {"id": f["id"], "kind": f["kind"], "impact": f["impact"], "loc": f["loc"], "q": f["q"][:90]}
                for f in s["findings"]
            ],
        }
        for s in compact
    ]
    return json.dumps(slim, ensure_ascii=False, separators=(",", ":"))


def build_global_editor_prompt(
    main_text: str,
    local_sections: list[dict[str, Any]],
    *,
    page_images: list[str] | None = None,
    basis_text: str = "",
    ledger_text: str = "",
    prior_art_text: str = "",
    focus: str = "",
) -> str:
    """Build Stage 2 whole-paper editorial consolidation prompt (unanchored audit first, then family merge)."""
    vis = (
        f"Rendered main-paper pages staged ({', '.join(page_images[:9])}): "
        "inspect visual balance, whitespace, figure/table clutter, and captions.\n"
        if page_images
        else ""
    )
    cue_blk = f"Author priority focus / family sweep cue: {focus}\n" if focus else ""
    ctx_blk = "\n\n".join(b for b in (basis_text, prior_art_text, ledger_text) if b)
    ctx_blk = f"{ctx_blk}\n\n" if ctx_blk else ""
    local_json = _serialize_local_findings_lossless(local_sections)
    return (
        "You are a Senior Developmental Editor performing a WHOLE-PAPER editorial audit & consolidation pass.\n"
        "Execute in TWO strict mental steps:\n"
        "  STEP A (Independent Global Read FIRST — before looking at local findings): Read the full main manuscript, "
        "staged PDF pages, and Paper Basis (Venue Caliper + Provenance Ledger if present) to spot: "
        "(i) narrative spine breaks or repeated setup across sections (`coherence`), "
        "(ii) section proportion imbalances vs venue caliper (`proportion`, e.g. under-developed Intro or bloated Setup), "
        "(iii) accumulated micro-patch scars / parenthetical caveat stacks (`patch_scar`), and "
        "(iv) cross-section exhibit/caption/layout defects (`exhibit`).\n"
        "  STEP B (Consolidate into Defect Families & Rewrite Plan): Merge Stage 1 local section findings + your Step A "
        "global findings into thematic `defect_families` (preserving EVERY original finding ID & anchor — never drop findings!). "
        "Flag ONLY manuscript design constants, metrics, or baselines lacking verified provenance in `unresolved_provenance` "
        "(do NOT list missing `.rds/paper_basis.json` metadata itself as an unresolved constant; remember: a config proves WHAT "
        "value was used, not WHY; never invent optimal rationales or unverified numbers). "
        "Emit a section-level batch `rewrite_plan` deciding whether each section needs `rewrite_section`, `rewrite_paragraph`, "
        "`fix_exhibit`, or `verify_source` so the author does ONE clean-room rewrite instead of piecemeal sentence patches.\n"
        f"{vis}{cue_blk}Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
        '{"global_verdict": {"narrative_spine": "1-sentence diagnosis", "patch_scar_level": "low|medium|high", '
        '"proportion_note": "1-sentence balance note vs venue caliper", "ready_for_human": true|false}, '
        '"global_findings": [{"id": "G01", "location": "Intro / Global / Fig 3", '
        '"kind": "coherence|proportion|patch_scar|exhibit|setup|bridge|register|framing", '
        '"impact": "block|friction", "anchor": "verbatim phrase or exhibit", '
        '"reader_question": "...", "missing": "...", '
        '"action": "verify_source|rewrite_paragraph|rewrite_section|fix_exhibit"}], '
        '"defect_families": [{"family": "short_snake_name", "kind": "setup|bridge|register|framing|coherence|proportion|patch_scar|exhibit", '
        '"impact": "block|friction", "summary": "1-sentence family diagnosis", '
        '"finding_ids": ["S01", "G01"], "sections": ["Method", "Experiments"], '
        '"action": "verify_source|rewrite_paragraph|rewrite_section|fix_exhibit"}], '
        '"rewrite_plan": [{"section": "Method", "finding_count": 5, "families": ["design_provenance", "unit_circle_bridge"], '
        '"action": "rewrite_section", "target_scope": "§3.1-3.2", "guidance": "1-sentence clean-room rewrite directive"}], '
        '"unresolved_provenance": [{"item": "69-sample budget", "location": "§3.1", "needed": "verify prior paper citation or state fixed setting"}]}\n\n'
        f"{ctx_blk}--- FULL MAIN PAPER (APPENDIX EXCLUDED) ---\n{main_text[:65_000]}\n--- END MAIN PAPER ---\n\n"
        f"--- STAGE 1 LOCAL SECTION FINDINGS (CONSOLIDATE IN STEP B) ---\n{local_json}\n--- END LOCAL FINDINGS ---"
    )
