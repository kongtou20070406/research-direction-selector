"""Prompt builders, strict JSON schemas, and Markdown renderers for pi_flow.py."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[2]
PAPER_SCRIPTS = REPO_ROOT / "skills" / "paper-write" / "scripts"
if str(PAPER_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(PAPER_SCRIPTS))
import review_panel_prompts  # noqa: E402

PI_AGENTS_DIR = REPO_ROOT / "extras" / "pi" / "agents"


def load_role_prompt(role_name: str) -> str:
    """Read the markdown body of extras/pi/agents/<role_name>.md (stripping YAML frontmatter)."""
    path = PI_AGENTS_DIR / f"{role_name}.md"
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8-sig")
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            return parts[2].strip()
    return text.strip()


def build_falsify_worker_prompt(role: str, target: str, *, focus: str = "") -> str:
    extra = f"\nSpecific focus: {focus}\n" if focus else ""
    if role == "rival-hypothesis":
        return (
            f"Target claim / question to falsify:\n{target}\n{extra}\n"
            "Inspect relevant files in the workspace (stay <=10 tool calls, read-only).\n"
            "Output ONLY one valid JSON object matching this exact schema (no prose outside JSON):\n"
            "{\n"
            '  "role": "rival-hypothesis",\n'
            '  "rival_hypotheses": [{"id": "H1", "statement": "...", "mechanism": "...", "evidence_refs": ["path:line"]}],\n'
            '  "weakest_assumption": "Single assumption most likely to fail",\n'
            '  "minimal_5min_probe": {"setup": "...", "falsifies_if": "...", "supports_if": "..."},\n'
            '  "confidence": "high|medium|low"\n'
            "}\n"
        )
    if role == "code-auditor":
        return (
            f"Target claim / mechanism to audit against actual code:\n{target}\n{extra}\n"
            "Read the real implementation files (stay <=12 tool calls, read-only). Cite exact path:line.\n"
            "Output ONLY one valid JSON object matching this exact schema (no prose outside JSON):\n"
            "{\n"
            '  "role": "code-auditor",\n'
            '  "files_checked": ["relative/path.py"],\n'
            '  "defects": [{"severity": "fatal|major|minor", "location": "path:line", "issue": "...", "trigger": "..."}],\n'
            '  "verified_invariants": ["Invariant verified directly in code"],\n'
            '  "confidence": "high|medium|low"\n'
            "}\n"
        )
    return (
        f"Target claim / method for prior-art & baseline check:\n{target}\n{extra}\n"
        "Check local files/notes/docs (stay <=10 tool calls, read-only). Never fabricate citations.\n"
        "Output ONLY one valid JSON object matching this exact schema (no prose outside JSON):\n"
        "{\n"
        '  "role": "prior-art",\n'
        '  "closest_baselines": [{"name": "...", "overlap": "...", "verified_source": "path or unverified lead"}],\n'
        '  "strawman_risks": ["Missing strong baseline or unfair comparison"],\n'
        '  "known_dead_ends": ["Relevant dead end or pitfall from local records"],\n'
        '  "confidence": "high|medium|low"\n'
        "}\n"
    )


def build_falsify_synth_prompt(target: str, worker_outputs: dict[str, Any]) -> str:
    payload = json.dumps(worker_outputs, ensure_ascii=False, indent=2)
    return (
        f"Synthesize 3 independent falsification workers for:\n{target}\n\n"
        "Rules: preserve real disagreements; never invent facts absent from worker outputs; "
        "elevate proven path:line code defects above speculation.\n"
        "Output ONLY one valid JSON object matching this schema:\n"
        "{\n"
        '  "verdict": "sound_so_far|needs_probe|fatal_defect_found",\n'
        '  "summary": "2-3 crisp sentences synthesizing the strongest evidence.",\n'
        '  "top_rival_hypotheses": ["H1: ...", "H2: ..."],\n'
        '  "confirmed_code_defects": [{"severity": "fatal|major|minor", "location": "path:line", "issue": "..."}],\n'
        '  "prior_art_risks": ["..."],\n'
        '  "crucial_5min_probe": "Single highest-leverage discriminator test to run next.",\n'
        '  "disagreements": ["Any unresolved disagreement across workers, or empty list"]\n'
        "}\n\n"
        f"WORKER OUTPUTS:\n{payload}\n"
    )


def build_verify_coder_prompt(task: str, *, feedback: str = "", verify_cmd: str = "") -> str:
    cmd_note = f"\nVerification command that will be run after your edit: `{verify_cmd}`\n" if verify_cmd else ""
    fb_note = (
        f"\nPrevious attempt FAILED deterministic or adversarial review. Fix ONLY the concrete issues below:\n{feedback}\n"
        if feedback
        else ""
    )
    return (
        f"Implement the following task cleanly in the current workspace:\n{task}\n{cmd_note}{fb_note}\n"
        "Rules: keep edits minimal and targeted; do not delete or weaken existing tests; "
        "run quick sanity checks if available.\n"
        "When finished, output ONLY one valid JSON object:\n"
        '{\n  "changed_files": ["path"],\n  "summary": "1-2 sentences of what changed",\n  "self_check": "Command/check run or none"\n}\n'
    )


def build_verify_blind_prompt(task: str, diff_text: str, verify_result: dict[str, Any]) -> str:
    v_str = json.dumps(verify_result, ensure_ascii=False, indent=2)
    return (
        "You are a BLIND adversarial verifier. You have NOT seen the coder's chat or rationale.\n"
        f"ORIGINAL TASK SPEC:\n{task}\n\n"
        f"DETERMINISTIC CHECK RESULT:\n{v_str}\n\n"
        f"DIFF / CHANGED SNAPSHOT:\n{diff_text[:24000]}\n\n"
        "Read relevant workspace files if needed (<=8 tool calls, read-only). Try to break the change.\n"
        "Output ONLY one valid JSON object:\n"
        "{\n"
        '  "verdict": "PASS|REJECT",\n'
        '  "blockers": [{"severity": "fatal|major|minor", "location": "path:line", "issue": "...", "minimal_fix": "..."}],\n'
        '  "edge_cases_checked": ["..."],\n'
        '  "summary": "1-2 sentences summarizing verification outcome."\n'
        "}\n"
    )


def build_panel_single_prompt(persona: str, manuscript: str, *, venue: str, sha: str, focus: str = "") -> str:
    return review_panel_prompts.build_prompt(persona, manuscript, venue=venue, sha=sha, focus=focus)


def build_panel_compare_prompt(draft_a: str, draft_b: str, *, venue: str, focus: str = "") -> str:
    return review_panel_prompts.build_compare_prompt(draft_a, draft_b, venue=venue, focus=focus)


def build_map_item_prompt(item: str, instruction: str) -> str:
    return (
        f"Target item: `{item}`\n"
        f"Instruction:\n{instruction}\n\n"
        "Inspect this item directly (stay <=8 tool calls, read-only; do NOT modify files).\n"
        "Output ONLY one valid JSON object:\n"
        "{\n"
        f'  "item": {json.dumps(item)},\n'
        '  "status": "ok|issue|skipped",\n'
        '  "gist": "1-2 sentence concise takeaway",\n'
        '  "findings": [{"severity": "fatal|major|minor|info", "location": "path:line", "detail": "..."}]\n'
        "}\n"
    )


def build_map_reduce_prompt(reduce_instruction: str, item_results: list[dict[str, Any]]) -> str:
    compact = [
        {"item": r.get("item"), "ok": r.get("ok"), "parsed": r.get("parsed"), "error": r.get("error")}
        for r in item_results
    ]
    return (
        f"Reduce instruction:\n{reduce_instruction}\n\n"
        "Aggregate the per-item worker results below without inventing unsupported claims.\n"
        "Output ONLY one valid JSON object:\n"
        "{\n"
        '  "summary": "2-3 sentence synthesis",\n'
        '  "top_findings": [{"severity": "fatal|major|minor|info", "item": "...", "detail": "..."}],\n'
        '  "action_items": ["..."]\n'
        "}\n\n"
        f"ITEM RESULTS:\n{json.dumps(compact, ensure_ascii=False, indent=2)[:28000]}\n"
    )


def render_falsify_md(result: dict[str, Any]) -> str:
    syn = result.get("synthesis") or {}
    lines = [
        f"# Falsification Report (`{result.get('run_id', '')}`)",
        "",
        f"- Target: {result.get('target', '')}",
        f"- Verdict: **`{syn.get('verdict', 'unknown')}`** · Wall: `{result.get('wall_sec', 0):.1f}s`",
        f"- Summary: {syn.get('summary') or '(synthesis unavailable)'}",
        "",
        "## Competing Hypotheses",
        *(f"- {h}" for h in (syn.get("top_rival_hypotheses") or ["None reported."])),
        "",
        "## Confirmed Code Defects",
        *(
            f"- **[{d.get('severity', 'info').upper()}]** (`{d.get('location', '?')}`) {d.get('issue', '')}"
            for d in (syn.get("confirmed_code_defects") or [])
        ),
    ]
    if not syn.get("confirmed_code_defects"):
        lines.append("- None.")
    lines.extend([
        "",
        "## Prior-Art & Baseline Risks",
        *(f"- {r}" for r in (syn.get("prior_art_risks") or ["None reported."])),
        "",
        "## Crucial 5-Minute Discriminator Probe",
        f"- {syn.get('crucial_5min_probe') or 'None proposed.'}",
    ])
    return "\n".join(lines) + "\n"


def render_panel_md(result: dict[str, Any]) -> str:
    if result.get("mode") == "compare":
        votes = result.get("votes") or {}
        lines = [
            f"# Blind Pairwise Panel (`{result.get('venue', 'ICML')}`)",
            "",
            f"- Candidate: `{result.get('candidate')}` vs. Baseline: `{result.get('baseline')}`",
            f"- Votes (`n={result.get('n_judges', 0)}`): `candidate={votes.get('candidate', 0)}`, "
            f"`baseline={votes.get('baseline', 0)}`, `tie={votes.get('tie', 0)}`, `error={votes.get('error', 0)}`",
            f"- Soundness Regressions Flagged on Candidate: `{result.get('candidate_soundness_regressions', 0)}`",
            f"- Recommended Action: **`{result.get('recommended_action', 'human_review')}`**",
        ]
        for j in result.get("judges") or []:
            lines.append(
                f"- Judge `{j.get('judge_id')}` (slot A=`{j.get('slot_a')}`): "
                f"prefers **`{j.get('mapped_preferred', 'error')}`**, "
                f"regression=`{j.get('mapped_regression', 'none')}` — {j.get('human_decision_note', j.get('error', ''))}"
            )
        return "\n".join(lines) + "\n"

    triage = result.get("triage") or {}
    lines = [
        f"# Blind Paper Panel (`{result.get('venue', 'ICML')}`)",
        "",
        f"- Target: `{result.get('target')}` (`sha256:{result.get('manuscript_sha', '')}`)",
        f"- Recommended Gate: **`{triage.get('recommended_gate', 'review_error')}`** · Wall: `{result.get('wall_sec', 0):.1f}s`",
        "",
        "| Reviewer | Score | Decision | Alignment | Plain Essence |",
        "|---|---:|---|---|---|",
    ]
    for r in result.get("reviews") or []:
        if not r.get("ok"):
            lines.append(f"| {r.get('persona')} | — | ERROR | — | {str(r.get('error', 'failed')).replace('|', '/')} |")
        else:
            ess = str(r.get("plain_essence") or "").replace("|", "/")[:140]
            lines.append(f"| {r.get('persona')} | {r.get('score_6')}/6 | {r.get('decision')} | {r.get('claim_alignment')} | {ess} |")
    lines.extend([
        "",
        f"## Bucket A `[EVIDENCE]` ({len(triage.get('evidence_blockers') or [])})",
        *(
            [f"- **[{b.get('severity', '').upper()} · {b.get('kind', '')}]** (`{b.get('location', '?')}`) {b.get('issue', '')}" for b in (triage.get("evidence_blockers") or [])]
            or ["- None."]
        ),
        "",
        f"## Bucket B `[STORY/PROSE]` ({len(triage.get('story_prose_blockers') or [])})",
        *(
            [f"- **[{b.get('severity', '').upper()} · {b.get('kind', '')}]** (`{b.get('location', '?')}`) {b.get('issue', '')}" for b in (triage.get("story_prose_blockers") or [])]
            or ["- None."]
        ),
    ])
    return "\n".join(lines) + "\n"
