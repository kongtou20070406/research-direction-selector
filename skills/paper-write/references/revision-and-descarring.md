# Revision, De-Scarring, and Precision Calibration (1 -> N)

Initial drafting (`0 -> 1`) builds structure from `FACT_LEDGER` and an exemplar while preventing overclaims. Multi-round revision (`1 -> N`) faces two opposite failure modes at once:
1. **Defensive patch accumulation ("audit scars"):** earlier audit or objection rounds staple internal bookkeeping terms, undefined-symbol brackets, inline single-sample outliers, and repeated protocol tags directly onto main-text sentences.
2. **Solo over-pruning ("cutting load-bearing walls"):** a single-model smoothing pass strips required resolution anchors, hides slowdowns next to speedups, or rounds gaps into table contradictions.

Never discard a polished draft to rewrite from scratch, and never run a solo de-defending pass without cross-checking against raw tables and operator complexity.

## 1. Three-Bucket Triage Before Editing

Classify every qualifier, parenthetical, or caveat into one of three buckets before changing `.tex`:

| Bucket | Typical Symptoms | Required Action |
| :--- | :--- | :--- |
| **1. Internal audit scars (Delete / neutralize)** | `locally archived endpoints`, `archived runs`, `audit verdict`; Page-1 caption disclaimers citing `Eq. (1)` or initial states before Method defines them; inline `worst -0.16 dB` stuffed into a main-text highlight sentence when per-clip/per-scene extremes already sit in an Appendix table; apologetic verbs (`trailing BaselineB at ...`). | Replace bookkeeping words with neutral reporting prose (`"Dashes indicate no corresponding result is reported"`); explain Figure 1 geometrically in plain words and leave state-injection algebra to Method; keep mean + 95% CI + win count + Appendix table pointer in main prose; state trade-offs plainly (`"about 0.07 dB below BaselineB, with 49.0% fewer MACs at 256^2"`). |
| **2. Repeated contract tags (Consolidate once)** | `(FP32 forward evaluation)` in Introduction bullets; `pure IEEE FP32` across 5+ captions; `complete-model` in every paragraph; `<N> non-mixer parameter keys` repeated across main tables, prose, and Appendix. | Declare global evaluation conventions once in Experimental Setup (`§3.1` / `§5.1`: precision, whole-model accounting, fixed backbone architecture), keep exact key-count verification once in the Appendix if needed, and drop redundant copies elsewhere. |
| **3. Load-bearing scope anchors (Keep intact)** | Quantitative inference slowdown next to a quantitative training speedup; `at 256^2` on an $O(m^2)$ operator or across mixed-resolution benchmarks (`256^2` vs. `720p`); exact unrounded table deltas (`0.074 dB`); clip vs. independent-video granularity; local vs. global contraction scope. | **Never delete.** Keep same-paragraph speedup/slowdown ratio symmetry (`5.6x faster training` paired with `5.5-7.7x slower unfused inference; Table 9`); keep `at 256^2` on headline compute claims and standalone captions when complexity scales superlinearly; verify wording against unrounded cells (`0.074` -> `about 0.07 below`, never `within 0.07`). |

## 2. Source Prevention Rule (During Everyday Edits)

When fixing an audit finding or reviewer objection on an existing draft, **edit the verb or move the detail to its canonical home**:
- Protocol and accounting conventions -> Experimental Setup (`§3.1` / `§5.1`) once.
- Full baseline columns and per-scene / per-clip worst cases -> Appendix tables (cited from main text).
- Regime and scaling boundaries -> Limitations (`§7`).
- Do **not** append parenthetical hedges onto the Abstract, Introduction contribution bullets, Figure 1 caption, or section-closing takeaways.

## 3. Three-Step Cross-Audited Polish Loop (Before Freeze / Submission)

Run this loop before `--no-sorry` submission builds, before `freeze_review.py` on a multi-round manuscript, or whenever `paper_gate.py` reports `audit-scar` warnings:

1. **Step 1 — Read-only candidate list (Lead):** Read all `sections_en/*.tex` and Appendix tables. List proposed edits grouped by Buckets 1–2, and explicitly list the Bucket 3 restraints kept untouched (e.g., no `outperform`/`ranks first` inflation, explicit Limitations section, full Appendix outlier tables). Do not edit `.tex` yet.
2. **Step 2 — Parallel dual read-only cross-audit (Brake + Cold Scan):**
   - **Table & math brake (`scripts/dispatch_gpt.py -m independent-reviewer -s read-only`):** Pass the candidate list, `.tex` sections, and raw tables. Ask it to rate every candidate `AGREE_CLEAN | PARTIAL | DISAGREE_KEEP`—checking specifically for selective cost omission, unrounded table arithmetic contradictions, stripped resolution anchors on superlinear operators, and historical over-assertions (`not reported` vs. `not evaluated`)—plus scan the full draft for under-defended unit or scope slips (e.g., `clips` vs. `independent videos`, measured band vs. blanket isotropy, local vs. global contraction).
   - **Cold-reader scan (`research` subagent, read-only):** Read the full draft cold as an external reviewer to flag any remaining repetition scars, defensive phrasing, or awkward transitions missed by the Lead.
3. **Step 3 — Reconcile, sync EN + ZH, and compile:** Present consensus edits and any auditor brake points concisely. Once aligned, apply the agreed changes across both `latex/sections_en/*.tex` and `latex/sections_zh/*.tex` in one pass, then run `check_sentence_clarity.py --submission-mode --strict-deai` and `paper_gate.py --fix --compile`.

## 4. Anti-Oscillation Protocol (Story Spine, Max 2 Rounds, Score Ratchet)

Multi-round hostile review loops easily degrade a solid `7/10` draft into a self-sabotaging `6/10` draft when each objection is patched inline into high-salience slots. Prevent regression with four hard habits:

1. **Lock a 3-sentence Story Spine in `NOTEBOOK.md` before `V1 -> final`**: (a) 1-sentence core contribution, (b) 3 headline verified numbers, and (c) 1-sentence honest trade-off boundary. No revision pass may break this spine without researcher sign-off.
2. **Enforce unique landing zones (four buckets, no cross-slot stuffing)**:
   - *Hard flaw / unfair baseline*: run the missing experiment or delete the overclaiming verb (never staple a defensive bracket).
   - *Real trade-off / complementary regime*: present as a unified comparison table/paragraph in `Experiments`; keep Abstract ending and Conclusion opening anchored on the core contribution, never on rival wins or `"CI crosses zero"`.
   - *Theorem scope / non-end-to-end bound*: state **once** in `Setup` or `Limitations`, never repeat across Abstract, Intro, and Captions.
   - *Non-feature lists (`zero EMA / zero halting head / zero step clock`)*: delete or compress into one positive Method sentence stating what the model *uses*.
3. **Cap full revision cycles at 2 rounds (`V1 evidence/cuts -> V2 de-scar -> Freeze`)**: avoid open-ended `V5..V8` micro-patching.
4. **Score ratchet**: compare `review_panel.py` (`fair,hostile`) scores before and after edits. If fixing a `hostile` Minor drops the `fair` score by hurting narrative clarity or burying the contribution, revert the inline edit and relocate the caveat to `Experiments` or `Limitations`.
