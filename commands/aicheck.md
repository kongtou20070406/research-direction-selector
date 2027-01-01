---
name: aicheck
description: "Strictly read-only whole-repo AI-flavor & structural prose audit (deterministic scripts + 6-axis diagnosis)."
disable-model-invocation: true
---

# AI-Flavor Check (Read-Only)

**Hard contract: strictly read-only — NEVER edit any file. Diagnose only; scope the entire paper repo (never single-file tunnel vision).**

**Pass 1 (0-token whole-repo pre-scan):**
- `rds doc audit <target>` (sequential DAG + AI-smell + archive readability across `.md`/`.tex`)
- `rds paper-audit <paper_dir>` (`paper_narrative_checks.py` + `plain_check.py --mode prose`)
- Optional: `python skills/paper-write/scripts/cadence_audit.py <pdf_or_tex> --top-k 5 --lexical-addon`.

**Pass 2 (6-axis whole-repo structural AI-flavor audit; no 5-item cap):**
1. **Rebuttal tone & defensive caveat blocks:** Disclaimers/caveats outside Limitations/Appendix.
2. **Table recitation & number stuffing:** Row readback in prose instead of 1–2 anchors.
3. **Coined jargon & nominalizations:** Invented compound headings, abstract-noun subjects, synonym cycling.
4. **Puffery, `-ing` commentary tails & evasive spin:** Buzzwords, `, demonstrating/highlighting...` tails, `"slightly lower yet competitive"`.
5. **Metronome antithesis rhythm & blog/lecture register:** `"not X, but Y"`/`"while A, B"` chains, uniform cadence, staged Q&A (`Let's pause`, `Here's the catch`).
6. **Patch-graft seams:** Bolted-on semicolon/parenthetical clauses or tone splices.

**Output:** `DET_SIGNALS` summary; ranked table `Location | Axis | Quote | Why | Action` (`Keep`/`Move-to-Table`/`/unslop`, no 5-item cap; mark clean prose `CLEAN`); `AI_FLAVOR_VERDICT: LOW | MEDIUM | HIGH` with `/unslop` handoff ONLY on `MEDIUM`/`HIGH`.
